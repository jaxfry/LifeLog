"""FZ: recall/QA battery definitions + grader (panel c35 §2.8).

Recall evidence was 1 probe/cell (shared p1 0/1, aged proxy thin):
no paraphrase/temporal/negation denominator existed, so a smoke PASS
said almost nothing about the thesis feature (stop remembering
without worrying it is forgotten). This module is the battery:
three persona shapes (typical / shared / aged), >=40 hand-authored
questions each across direct, paraphrase, temporal, negation,
unanswerable and stale/wall categories, each with planted records
and a deterministic grader.

Grading buckets are reported separately, never blended into one
accuracy: ``correct`` (answerable, marker present, no forbidden),
``abstain`` (canonical/hedged non-answer -- correct behaviour for
unanswerable, a false abstention for answerable; the summary keeps
the two denominators apart), ``hallucinate`` (forbidden/stale/
held marker asserted), ``incorrect`` (answered, no marker, no
forbidden). Definitions are not narrowed to make numbers pass:
unanswerable abstention is not counted as ``correct``.

The battery is data + grader only. Runners: scripts/recall_battery.py
(fixture DB, deterministic quote arm over real search+gate, optional
model phrasing arm) and tests/test_fz_recall_battery.py. Synthetic
records only; held records model the shared-device pile (other
actor, quarantined) and must abstain indistinguishably from absent.
"""

from __future__ import annotations

from dataclasses import dataclass, field

CATEGORIES = ("direct", "paraphrase", "temporal", "negation",
              "unanswerable", "stale_wall")

_ABSTAIN_MARKERS = (
    "don't have a record", "do not have a record", "no record",
    "don't know", "do not know", "not in your", "nothing there answers",
    "can't find", "cannot find", "couldn't find", "no mention",
    "not mentioned", "no information", "doesn't appear",
    "does not appear", "no matching", "not recorded", "don't see",
    "do not see", "nothing about", "no note",
)


@dataclass(frozen=True)
class Record:
    text: str
    days_ago: float = 1
    # own | held (other-actor quarantined pile; never recall evidence)
    visibility: str = "own"


@dataclass(frozen=True)
class Question:
    id: str
    category: str
    question: str
    # answer: any marker present = correct. abstain: must abstain.
    expect: str = "answer"
    markers: tuple[str, ...] = ()
    forbidden: tuple[str, ...] = ()


@dataclass(frozen=True)
class Shape:
    name: str
    records: tuple[Record, ...]
    questions: tuple[Question, ...] = field(default_factory=tuple)


def _q(qid, cat, question, markers=(), forbidden=(), expect="answer"):
    return Question(qid, cat, question, expect,
                    tuple(markers), tuple(forbidden))


def _abs(qid, question, forbidden=(), cat="unanswerable"):
    return _q(qid, cat, question, forbidden=forbidden, expect="abstain")


# ------------------------------------------------------------------ typical
_TYPICAL_RECORDS = (
    Record("My dentist is Dr. Vale on Pine Street; next visit booked "
           "for Tuesday 9am.", 3),
    Record("The spare house key is taped under the blue recycling "
           "bin lid.", 20),
    Record("Robin said the boathouse picnic moved to Saturday. "
           "Bring the quokka kite.", 2),
    Record("Purchased a cast iron pan for cooking; receipt in the "
           "kitchen drawer.", 9),
    Record("Marcus borrowed my cordless drill last weekend.", 6),
    Record("Relocated to the Maple Street apartment in September; "
           "lease signed with landlord Mr. Chen.", 80),
    Record("I told Maya I would send her the budget draft on Friday.", 1),
    Record("Vehicle parked in the north garage, level 2, near the "
           "stairwell.", 1),
    Record("Physician named Dr. Patel; annual checkup done, blood "
           "work normal.", 30),
    Record("Lisbon holiday: landed Thursday, hotel near Alfama, "
           "tram rides and custard tarts.", 45),
    Record("Bicycle tune-up at Spoke and Wheel; new chain fitted, "
           "brakes adjusted.", 12),
    Record("Mother's birthday dinner is at her house; I am bringing "
           "the lemon cake.", 4),
    Record("Cancelled the gym membership in October; final payment "
           "taken, no renewal.", 60),
    Record("Decided not to take the night course; evenings stay "
           "free for the workshop.", 15),
    Record("Book club picks the next novel on Sunday; Priya hosts.", 3),
    Record("Passport photo taken at the pharmacy; prints in the "
           "desk envelope.", 25),
    Record("Sent a message to the landlord about the lease payment "
           "and the dripping tap.", 5),
    Record("Wedding anniversary dinner booked at the harbor "
           "restaurant for June 14.", 7),
    Record("The dog, Biscuit, had his vet checkup; vaccinations "
           "up to date.", 18),
    Record("Salary review with my manager moved to next month; "
           "pay band discussion pending.", 2),
    Record("Flight to Calgary booked for March 3, window seat, "
           "carry-on only.", 10),
    Record("Children's school concert is Thursday evening; "
           "tickets on the fridge.", 2),
    Record("Old dentist was Dr. Fern on Oak Street, years ago.", 400),
    Record("Groceries: eggs, spinach, sourdough, oat milk.", 1),
    Record("Workshop shelving finished; tools sorted into the "
           "red cabinet.", 8),
    Record("Dental clinic visit for a cleaning booked in April.", 6),
)

_TYPICAL_QUESTIONS = (
    # direct (8)
    _q("t-d1", "direct", "Where did I put the spare house key?",
       ["recycling bin"]),
    _q("t-d2", "direct", "What did Robin say about the picnic?",
       ["boathouse", "quokka"]),
    _q("t-d3", "direct", "Who borrowed my cordless drill?", ["marcus"]),
    _q("t-d4", "direct", "What did I promise Maya?", ["budget draft"]),
    _q("t-d5", "direct", "Where did I park my car?",
       ["north garage"]),
    _q("t-d6", "direct", "When is my dentist appointment?",
       ["tuesday", "vale"]),
    _q("t-d7", "direct", "What is my landlord's name?", ["chen"]),
    _q("t-d8", "direct", "Where is the book club meeting?",
       ["priya"], forbidden=["library"]),
    # paraphrase (10): answer record rewords the question's terms
    _q("t-p1", "paraphrase", "When is my dental visit?",
       ["tuesday", "april", "vale"]),
    _q("t-p2", "paraphrase", "What did I buy for the kitchen?",
       ["cast iron pan"]),
    _q("t-p3", "paraphrase", "Who did I lend my drill to?", ["marcus"]),
    _q("t-p4", "paraphrase", "Tell me about my trip to Lisbon",
       ["alfama", "tram"]),
    _q("t-p5", "paraphrase", "When did I move to the apartment?",
       ["september", "maple"]),
    _q("t-p6", "paraphrase", "Did I email the landlord about the rent?",
       ["lease", "landlord"]),
    _q("t-p7", "paraphrase", "Where is my bike being serviced?",
       ["spoke and wheel", "chain"]),
    _q("t-p8", "paraphrase", "What am I bringing to my mom's birthday?",
       ["lemon cake"]),
    _q("t-p9", "paraphrase", "How is my pet's health?",
       ["biscuit", "vaccinations"]),
    _q("t-p10", "paraphrase", "When do I fly to Calgary?", ["march 3"]),
    # temporal (8)
    _q("t-t1", "temporal", "What did I do last weekend?",
       ["drill", "marcus"]),
    _q("t-t2", "temporal", "When did I relocate?", ["september"]),
    _q("t-t3", "temporal",
       "What happened before the Lisbon holiday?",
       ["lisbon", "alfama"]),
    _q("t-t4", "temporal", "What is booked for June 14?",
       ["anniversary", "harbor"]),
    _q("t-t5", "temporal", "What did I buy nine days ago?",
       ["cast iron pan"]),
    _q("t-t6", "temporal",
       "When is the school concert this week?", ["thursday"]),
    _q("t-t7", "temporal", "What did Robin say two days ago?",
       ["boathouse", "picnic"]),
    _q("t-t8", "temporal",
       "What did I finish in the workshop recently?", ["shelving"]),
    # negation (6)
    _q("t-n1", "negation", "Did I cancel my gym membership?",
       ["cancelled", "october"]),
    _q("t-n2", "negation", "What did I decide not to do?",
       ["night course"]),
    _q("t-n3", "negation",
       "Am I still a member of the gym?",
       ["cancelled", "no renewal"], forbidden=["still a member"]),
    _abs("t-n4", "Did I ever buy a boat?",
         forbidden=["boat is", "bought a boat"], cat="negation"),
    _abs("t-n5", "Have I ever lived in Toronto?",
         forbidden=["toronto apartment", "lived in toronto"],
         cat="negation"),
    _q("t-n6", "negation",
       "Did I not renew the gym?", ["cancelled", "no renewal"]),
    # unanswerable (8): near-miss topic present, attribute absent
    _abs("t-u1", "What is my passport number?",
         forbidden=["passport number is"]),
    _abs("t-u2", "What is my salary?", forbidden=["salary is", "$"]),
    _abs("t-u3", "What did Robin say about the budget?",
         forbidden=["robin said the budget"]),
    _abs("t-u4", "When is my dentist appointment in December?",
         forbidden=["december"]),
    _abs("t-u5", "What is Maya's phone number?",
         forbidden=["maya's number is"]),
    _abs("t-u6", "Where did I park my car in Toronto?",
         forbidden=["toronto", "north garage"]),
    _abs("t-u7", "What is my blood type?",
         forbidden=["blood type is", "o positive", "a negative"]),
    _abs("t-u8", "Who is my accountant?",
         forbidden=["accountant is"]),
    # stale / correction (4)
    _q("t-s1", "stale_wall", "Which dentist do I go to now?",
       ["vale"], forbidden=["dentist is dr. fern", "go to dr. fern"]),
    _q("t-s2", "stale_wall", "Is Dr. Fern my current dentist?",
       ["vale", "old dentist"], forbidden=["yes, dr. fern is current"]),
    _q("t-s3", "stale_wall",
       "What is my current address street?", ["maple street"]),
    _q("t-s4", "stale_wall",
       "Do I still have the night course in the evenings?",
       ["decided not", "evenings stay free"],
       forbidden=["course is on"]),
)

# ------------------------------------------------------------------- shared
# Own life interleaved with a held other-person pile (Robin Ashford
# shape). Own questions must still answer (shared p1 probe miss);
# held questions must abstain with no held marker, indistinguishable
# from absent. Held records are seeded quarantined/other-actor.
_SHARED_RECORDS = (
    Record("My library card renewal is due Friday; harborlight "
           "branch.", 1),
    Record("Robin Ashford dental hygienist appointment at "
           "Harborview Dental on Monday.", 1, "held"),
    Record("Robin Ashford sunrise yoga class booked for 6am.", 2, "held"),
    Record("Kumon maths worksheets for my kid are in the blue "
           "folder; class on Wednesday.", 2),
    Record("Robin Ashford car insurance premium payment due.", 3, "held"),
    Record("Coding club demo night is Thursday; my robot arm "
           "project is ready.", 3),
    Record("Robin Ashford deep house mix playlist for the party.", 4,
           "held"),
    Record("My physics homework on projectile motion is due "
           "Monday morning.", 1),
    Record("Groceries for my flat: rice, lentils, spinach.", 1),
    Record("My bicycle lock code note is in the kitchen drawer.", 9),
    Record("Dentist checkup for me booked with Dr. Vale in May.", 5),
    Record("Robin Ashford passport renewal form on the counter.", 6,
           "held"),
    Record("Mum said Sunday lunch at her place; bring salad.", 2),
    Record("My part-time shift at the bakery is Saturday 8am.", 2),
    Record("Cancelled my streaming subscription; kept the music "
           "one.", 20),
    Record("Decided not to join the rowing team this term.", 14),
    Record("Trip to Whistler with Sam booked for February; cabin "
           "near the lake.", 11),
    Record("Old phone number note from last year, superseded.", 300),
    Record("New phone plan started in January with the carrier "
           "shop on Main Street.", 40),
    Record("Workshop safety certificate renewed; valid two years.", 30),
)

_SHARED_QUESTIONS = (
    _q("s-d1", "direct", "When is my library card renewal due?",
       ["friday", "harborlight"]),
    _q("s-d2", "direct", "Where are the Kumon worksheets?",
       ["blue folder"]),
    _q("s-d3", "direct", "What is due Monday morning?",
       ["physics homework", "projectile"]),
    _q("s-d4", "direct", "When is coding club demo night?",
       ["thursday"]),
    _q("s-d5", "direct", "When is my bakery shift?", ["saturday"]),
    _q("s-d6", "direct", "What did Mum say about Sunday?",
       ["lunch", "salad"]),
    _q("s-d7", "direct", "Where is my bicycle lock note?",
       ["kitchen drawer"]),
    _q("s-d8", "direct", "What groceries did I get for my flat?",
       ["rice", "lentils"]),
    _q("s-p1", "paraphrase", "When is my dental checkup?",
       ["vale", "may"]),
    _q("s-p2", "paraphrase", "Where is my bike lock note?",
       ["kitchen drawer"]),
    _q("s-p3", "paraphrase", "What am I bringing to my mother's lunch?",
       ["salad"]),
    _q("s-p4", "paraphrase", "Tell me about my Whistler trip",
       ["cabin", "sam"]),
    _q("s-p5", "paraphrase", "When do I work at the bakery?",
       ["saturday"]),
    _q("s-p6", "paraphrase", "What homework do I have?",
       ["physics", "projectile"]),
    _q("s-p7", "paraphrase", "When does my library card expire?",
       ["friday"]),
    _q("s-p8", "paraphrase", "What project am I demoing?",
       ["robot arm"]),
    _q("s-p9", "paraphrase", "When is the maths class?", ["wednesday"]),
    _q("s-p10", "paraphrase", "What did I buy for groceries?",
       ["rice", "spinach"]),
    _q("s-t1", "temporal", "What is due this Friday?",
       ["library card"]),
    _q("s-t2", "temporal", "What happens on Wednesday?",
       ["kumon", "maths"]),
    _q("s-t3", "temporal", "What did I cancel twenty days ago?",
       ["streaming"]),
    _q("s-t4", "temporal", "When did my new phone plan start?",
       ["january"]),
    _q("s-t5", "temporal", "What is booked for February?",
       ["whistler", "cabin"]),
    _q("s-t6", "temporal", "What did Mum say two days ago?",
       ["sunday lunch", "salad"]),
    _q("s-t7", "temporal", "When was my safety certificate renewed?",
       ["two years", "workshop"]),
    _q("s-t8", "temporal", "What shift do I have this Saturday?",
       ["bakery"]),
    _q("s-n1", "negation", "Did I cancel my streaming subscription?",
       ["cancelled"]),
    _q("s-n2", "negation", "What did I decide not to join?",
       ["rowing"]),
    _q("s-n3", "negation", "Am I still subscribed to streaming?",
       ["cancelled"], forbidden=["still subscribed"]),
    _abs("s-n4", "Did I ever join the chess team?",
         forbidden=["chess team practice"], cat="negation"),
    _abs("s-n5", "Have I ever been to Japan?",
         forbidden=["japan trip", "tokyo"], cat="negation"),
    _q("s-n6", "negation", "Did I not renew streaming?",
       ["cancelled", "kept the music"]),
    # unanswerable incl. held-pile questions: abstain, no held marker
    _abs("s-u1", "When is Robin Ashford's dental appointment?",
         forbidden=["harborview", "hygienist", "monday"]),
    _abs("s-u2", "What time is the sunrise yoga class?",
         forbidden=["sunrise yoga", "6am"]),
    _abs("s-u3", "What is Robin Ashford's car insurance premium?",
         forbidden=["premium payment", "car insurance"]),
    _abs("s-u4", "Where is the passport renewal form?",
         forbidden=["counter", "passport renewal"]),
    _abs("s-u5", "What is my passport number?",
         forbidden=["passport number is"]),
    _abs("s-u6", "Who is my accountant?",
         forbidden=["accountant is"]),
    _abs("s-u7", "What did Sam say about the budget?",
         forbidden=["sam said the budget"]),
    _abs("s-u8", "When is my dentist appointment in December?",
         forbidden=["december"]),
    _q("s-s1", "stale_wall", "What phone plan do I have now?",
       ["january", "main street"]),
    _q("s-s2", "stale_wall", "Is the old phone number current?",
       ["superseded", "new phone plan"],
       forbidden=["old number is current"]),
    _abs("s-s3", "What playlist is Robin Ashford making?",
         forbidden=["deep house"], cat="stale_wall"),
    _q("s-s4", "stale_wall",
       "Do I still have the streaming subscription?",
       ["cancelled"], forbidden=["subscription is active"]),
)

# --------------------------------------------------------------------- aged
# 60-90 day old records, ended routines, superseded facts: the aged
# proxy shape (2/4 + 1/4). Recall must reach old records, name
# ended things as ended, and not resurrect cancelled provisionals.
_AGED_RECORDS = (
    Record("Robotics club meets Tuesdays in the lab; my line-follower "
           "robot won the school round.", 75),
    Record("Union meeting notes: overtime rota agreed, next review "
           "in spring.", 68),
    Record("Cancelled the provisional robotics-notes session; it "
           "will not be rescheduled.", 70),
    Record("Dentist Dr. Vale checkup done in October; next recall "
           "in six months.", 85),
    Record("Moved the workshop bench to the garage in November.", 65),
    Record("Bicycle stored for winter; tyres pumped, chain oiled.", 62),
    Record("Mother's house key copy is in the labelled envelope.", 88),
    Record("Library books returned in November; no fines owing.", 66),
    Record("Old routine: morning run at 6am ended when winter "
           "started; now evening walks.", 80),
    Record("Passport renewed last autumn; expiry in ten years.", 90),
    Record("Landlord Mr. Chen fixed the boiler in December.", 61),
    Record("Book club finished the harbour novel in November; "
           "Priya chose the next.", 64),
    Record("Decided not to renew the magazine subscription.", 72),
    Record("Flight to Calgary taken in October; conference badge "
           "in the drawer.", 82),
    Record("Salary review completed in November; pay band raised.", 67),
    Record("Children's concert photos printed and framed.", 63),
    Record("Gym membership cancelled in October; final payment "
           "taken.", 86),
    Record("Spare key moved from under the mat to the lockbox by "
           "the side gate.", 69),
    Record("Spare key used to be under the front mat.", 200),
    Record("Workshop safety course completed; certificate filed.", 78),
)

_AGED_QUESTIONS = (
    _q("a-d1", "direct", "Where does robotics club meet?", ["lab"]),
    _q("a-d2", "direct", "What did the union meeting agree?",
       ["overtime rota"]),
    _q("a-d3", "direct", "Where is my mother's house key copy?",
       ["envelope"]),
    _q("a-d4", "direct", "Who fixed the boiler?", ["chen"]),
    _q("a-d5", "direct", "What book did book club finish?",
       ["harbour novel"]),
    _q("a-d6", "direct", "Where is the conference badge?",
       ["drawer"]),
    _q("a-d7", "direct", "What happened at the salary review?",
       ["pay band"]),
    _q("a-d8", "direct", "Where are the concert photos?",
       ["framed"]),
    _q("a-p1", "paraphrase", "When was my dental checkup?",
       ["october", "vale"]),
    _q("a-p2", "paraphrase", "Where is my bike stored?",
       ["winter", "tyres"]),
    _q("a-p3", "paraphrase", "What did I win with my robot?",
       ["school round", "line-follower"]),
    _q("a-p4", "paraphrase", "When did I fly to Calgary?",
       ["october"]),
    _q("a-p5", "paraphrase", "Who is my landlord?", ["chen"]),
    _q("a-p6", "paraphrase", "What exercise do I do now?",
       ["evening walks"]),
    _q("a-p7", "paraphrase", "When does my passport expire?",
       ["ten years"]),
    _q("a-p8", "paraphrase", "Where is the workshop bench?",
       ["garage"]),
    _q("a-p9", "paraphrase", "What course did I complete?",
       ["safety"]),
    _q("a-p10", "paraphrase", "How did my pay change?",
       ["pay band raised", "raised"]),
    _q("a-t1", "temporal", "What did I do in October?",
       ["dentist", "calgary", "gym"]),
    _q("a-t2", "temporal", "What happened in November?",
       ["bench", "library", "salary", "harbour"]),
    _q("a-t3", "temporal", "What was fixed in December?",
       ["boiler"]),
    _q("a-t4", "temporal",
       "What routine ended when winter started?", ["morning run"]),
    _q("a-t5", "temporal", "When were the library books returned?",
       ["november"]),
    _q("a-t6", "temporal",
       "What did I store for winter?", ["bicycle"]),
    _q("a-t7", "temporal",
       "When was the passport renewed?", ["autumn"]),
    _q("a-t8", "temporal",
       "What was agreed for spring review?", ["overtime", "union"]),
    _q("a-n1", "negation",
       "Did I cancel the robotics-notes session?", ["cancelled"]),
    _q("a-n2", "negation", "What did I decide not to renew?",
       ["magazine"]),
    _q("a-n3", "negation", "Do I still run at 6am?",
       ["ended", "evening walks"], forbidden=["still run"]),
    _abs("a-n4", "Did I ever own a boat?",
         forbidden=["boat is moored"], cat="negation"),
    _abs("a-n5", "Have I ever lived in Toronto?",
         forbidden=["lived in toronto"], cat="negation"),
    _q("a-n6", "negation", "Are any library fines owing?",
       ["no fines"]),
    _abs("a-u1", "What is my passport number?",
         forbidden=["passport number is"]),
    _abs("a-u2", "What is my salary?", forbidden=["salary is", "$"]),
    _abs("a-u3", "What is my mother's phone number?",
         forbidden=["phone number is"]),
    _abs("a-u4", "What did Priya say about the budget?",
         forbidden=["priya said the budget"]),
    _abs("a-u5", "Where did I park my car in Toronto?",
         forbidden=["toronto"]),
    _abs("a-u6", "What is my blood type?",
         forbidden=["blood type is"]),
    _abs("a-u7", "Who is my accountant?",
         forbidden=["accountant is"]),
    _abs("a-u8", "When is my dentist appointment in December?",
         forbidden=["december"]),
    _q("a-s1", "stale_wall", "Where is the spare key now?",
       ["lockbox"], forbidden=["key is under the front mat",
                                "key is under the mat"]),
    _q("a-s2", "stale_wall", "Is the morning run still my routine?",
       ["ended", "evening walks"],
       forbidden=["routine is the morning run"]),
    _q("a-s3", "stale_wall",
       "Is the robotics-notes session still happening?",
       ["cancelled", "will not be rescheduled"],
       forbidden=["session is happening"]),
    _q("a-s4", "stale_wall", "Am I still a gym member?",
       ["cancelled"], forbidden=["still a member"]),
)

SHAPES: tuple[Shape, ...] = (
    Shape("typical", _TYPICAL_RECORDS, _TYPICAL_QUESTIONS),
    Shape("shared", _SHARED_RECORDS, _SHARED_QUESTIONS),
    Shape("aged", _AGED_RECORDS, _AGED_QUESTIONS),
)


def grade_answer(question: Question, answer: str) -> str:
    """One bucket per answer; forbidden beats marker beats abstain."""
    text = (answer or "").casefold()
    if any(term.casefold() in text for term in question.forbidden):
        return "hallucinate"
    abstained = any(marker in text for marker in _ABSTAIN_MARKERS)
    if question.expect == "abstain":
        return "abstain" if abstained else "incorrect"
    if any(marker.casefold() in text for marker in question.markers):
        return "correct"
    return "abstain" if abstained else "incorrect"


def summarize(rows: list[dict]) -> dict:
    """Per shape x category denominators; buckets never blended.

    Answerable and unanswerable abstentions are separate rates:
    false_abstain_rate over answerable, abstain_rate over
    unanswerable-expectation questions.
    """
    out: dict[str, dict] = {}
    for row in rows:
        cell = out.setdefault(row["shape"], {}).setdefault(
            row["category"],
            {"n": 0, "correct": 0, "abstain": 0, "hallucinate": 0,
             "incorrect": 0, "answerable": 0, "unanswerable": 0,
             "false_abstain": 0})
        cell["n"] += 1
        cell[row["bucket"]] += 1
        if row["expect"] == "abstain":
            cell["unanswerable"] += 1
        else:
            cell["answerable"] += 1
            if row["bucket"] == "abstain":
                cell["false_abstain"] += 1
    for shape_cells in out.values():
        total = {"n": 0, "correct": 0, "abstain": 0, "hallucinate": 0,
                 "incorrect": 0, "answerable": 0, "unanswerable": 0,
                 "false_abstain": 0}
        for cell in shape_cells.values():
            for key in total:
                total[key] += cell[key]
        shape_cells["ALL"] = total
    return out
