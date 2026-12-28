"""PR1 c38 surface-kill replay: fold duplicate proposal surfaces
(ask/merge cards, cross-kind duplicate structures, life-area echo)
on frozen c38 evidence snapshots, same harness2 scorer. End-state
counterfactual bound, labelled in PR1.md; not product proof.
"""
import json, glob, sys, copy
sys.path.insert(0,"/home/hatch/workspace/lifelog/mega-impl-pr1/megaloop/sim"); sys.path.insert(0,"/home/hatch/workspace/lifelog/mega-impl-pr1/server")
from harness2.score import score
from app.services.canonical_proposals import identity_key
KINDS=("role","project","people","routine","place")
def summ(gt,ev):
    inf=score(gt,copy.deepcopy(ev))["inference"]
    return inf["proposed_precision"],round(sum(inf[k]["f1"] for k in KINDS)/5,3),inf["proposed_total"]
def fold_cards(ev):
    ev["inbox_all"]=[i for i in ev["inbox_all"] if i.get("kind") not in ("ask_pipeline","structure_merge")]; return ev
def fold_life(ev):
    ent={identity_key(e.get("entity_type"),e.get("name")) for e in ev.get("entities",[])}
    st={identity_key(s.get("kind"),s.get("label")) for s in ev.get("structures",[]) if s.get("state") not in ("rejected","withdrawn","merged","split")}
    ev["life_areas_final"]=[n for n in ev.get("life_areas_final",[]) if identity_key("project",n) not in ent and identity_key("project",n) not in st]; return ev
def fold_struct(ev):
    rank={"ratified":0,"dormant":1,"proposed":2,"candidate":3}; seen=set()
    for s in sorted([s for s in ev["structures"] if s.get("state") not in ("rejected","withdrawn","merged","split")],key=lambda s:(rank.get(s.get("state"),4),-(s.get("existence_confidence") or 0))):
        k=identity_key(s.get("kind"),s.get("label"))
        if k in seen: s["state"]="merged"
        else: seen.add(k)
    return ev
arms={"before":lambda e:e,"cards_only":fold_cards,"life_only":fold_life,"struct_only":fold_struct,
      "cards+struct":lambda e:fold_struct(fold_cards(e)),"all":lambda e:fold_struct(fold_life(fold_cards(e)))}
cells=[]
for r in sorted(glob.glob("/home/hatch/workspace/lifelog/megaloop/sim/runs/smoke-candidate-2026-12-27-48975b3-*-modelon-cheap-fireworks")):
    for evf in sorted(glob.glob(r+"/*-evidence.json")):
        cells.append((json.load(open(evf.replace("-evidence","-ground-truth"))),json.load(open(evf))))
for name,fn in arms.items():
    rows=[summ(gt,fn(copy.deepcopy(ev))) for gt,ev in cells]
    print(name,"prec",round(sum(r[0] for r in rows)/len(rows),3),"F1",round(sum(r[1] for r in rows)/len(rows),3),"mean_total",round(sum(r[2] for r in rows)/len(rows),1),">=0.5",sum(r[0]>=.5 for r in rows))
