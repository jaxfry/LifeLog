"""Snapshot-fitted calibration for inference confidence (lane AQ).

Reviewer objection (megaloop report, agency map): hand-weighted
constants dressed as probability, with calibration debt growing faster
than calibration data. The ask ledger already stores a decision-time
snapshot per ask (``calibration_snapshot`` in inference.py) and the
user's verdict closes the row; this module fits those snapshots to
verdicts so a displayed/ranked confidence can be corrected by measured
outcomes instead of another invented constant.

Two targets, fitted separately because they are separate claims:
existence (was there a real recurring structure? ratified *or*
corrected = yes, rejected = no) and label (was the name/kind right?
ratified = yes, corrected/rejected = no). Deferred/ignored/expired
asks carry no truth verdict and never enter the fit.

Honesty rules: below ``MIN_FIT_N`` verdicts the fit is the identity
(no fake precision from three answers); bin rates are Beta-smoothed
and isotonic (monotonic in predicted confidence); per-kind bins are
used only with enough kind-local verdicts, else the global bin.
Calibration adjusts *ranking* (which proposal is asked first); it
never moves propose thresholds, state transitions, or ratification —
those stay deterministic law.
"""

from dataclasses import dataclass, field

MIN_FIT_N = 20
MIN_KIND_BIN_N = 10
MIN_BIN_N = 5
_BIN_EDGES = (0.0, 0.5, 0.6, 0.7, 0.8, 0.9, 1.01)
# Beta(2, 2) smoothing: a bin with no verdicts sits at 0.5 with wide
# uncertainty instead of asserting 0 or 1.
_PRIOR_ALPHA = 2.0
_PRIOR_BETA = 2.0

_EXISTENCE_YES = {"ratified", "corrected"}
_EXISTENCE_NO = {"rejected"}
_LABEL_YES = {"ratified"}
_LABEL_NO = {"corrected", "rejected"}


@dataclass
class _Bin:
    n: int = 0
    yes: int = 0

    @property
    def rate(self) -> float:
        return (self.yes + _PRIOR_ALPHA) / (
            self.n + _PRIOR_ALPHA + _PRIOR_BETA)


@dataclass
class CalibrationFit:
    """Fitted snapshot->verdict mapping. ``n`` counts verdict rows."""

    n: int = 0
    brier: float | None = None
    ece: float | None = None
    # target -> bin rates (isotonic), aligned with _BIN_EDGES
    bins: dict[str, list[float]] = field(default_factory=dict)
    bin_counts: dict[str, list[int]] = field(default_factory=dict)
    # (target, kind) -> bin rates / counts
    kind_bins: dict[tuple[str, str], list[float]] = field(
        default_factory=dict)
    kind_bin_counts: dict[tuple[str, str], list[int]] = field(
        default_factory=dict)
    overall: dict[str, float] = field(default_factory=dict)


def _bin_index(p: float) -> int:
    for i in range(len(_BIN_EDGES) - 1):
        if _BIN_EDGES[i] <= p < _BIN_EDGES[i + 1]:
            return i
    return len(_BIN_EDGES) - 2


def _isotonic(bins: list[_Bin]) -> list[float]:
    """Pool-adjacent-violators over bins that have verdicts.

    Empty bins carry no evidence: they neither drag the fit toward
    the prior nor assert a rate; they inherit the nearest fitted
    bin at or below them (the lowest fitted rate below the range).
    """
    present = [i for i, b in enumerate(bins) if b.n]
    if not present:
        return [round(b.rate, 4) for b in bins]
    rates = [bins[i].rate for i in present]
    weights = [
        bins[i].n + _PRIOR_ALPHA + _PRIOR_BETA for i in present]
    i = 0
    while i < len(rates) - 1:
        if rates[i] <= rates[i + 1]:
            i += 1
            continue
        total_w = weights[i] + weights[i + 1]
        pooled = (rates[i] * weights[i]
                  + rates[i + 1] * weights[i + 1]) / total_w
        rates[i] = rates[i + 1] = pooled
        weights[i] = weights[i + 1] = total_w
        if i > 0:
            i -= 1
    fitted = dict(zip(present, rates, strict=True))
    out: list[float] = []
    last = rates[0]
    for idx in range(len(bins)):
        if idx in fitted:
            last = fitted[idx]
        out.append(round(last, 4))
    return out


def _entry_parts(entry: object) -> tuple[str | None, dict]:
    if isinstance(entry, dict):
        return entry.get("verdict"), entry.get("snapshot") or {}
    return getattr(entry, "verdict", None), getattr(
        entry, "snapshot", None) or {}


def fit_calibration(entries: object) -> CalibrationFit:
    """Fit from ask-ledger rows (objects or dicts with verdict+snapshot)."""
    targets = {
        "existence": (_EXISTENCE_YES, _EXISTENCE_NO,
                      "existence_confidence"),
        "label": (_LABEL_YES, _LABEL_NO, "label_confidence"),
    }
    raw: dict[str, list[_Bin]] = {
        t: [_Bin() for _ in range(len(_BIN_EDGES) - 1)] for t in targets
    }
    kind_raw: dict[tuple[str, str], list[_Bin]] = {}
    totals: dict[str, _Bin] = {t: _Bin() for t in targets}
    n = 0
    brier_sum = 0.0
    ece_bins = [_Bin() for _ in range(len(_BIN_EDGES) - 1)]
    ece_pred: list[float] = [0.0] * (len(_BIN_EDGES) - 1)
    for entry in entries or []:
        verdict, snapshot = _entry_parts(entry)
        if verdict not in _EXISTENCE_YES | _EXISTENCE_NO:
            continue
        n += 1
        kind = str(snapshot.get("kind") or "")
        for target, (yes_set, no_set, key) in targets.items():
            if verdict not in yes_set | no_set:
                continue
            p = snapshot.get(key)
            if not isinstance(p, (int, float)):
                continue
            p = max(0.0, min(1.0, float(p)))
            yes = verdict in yes_set
            idx = _bin_index(p)
            for store in (raw[target], totals[target]):
                if isinstance(store, list):
                    store[idx].n += 1
                    store[idx].yes += int(yes)
                else:
                    store.n += 1
                    store.yes += int(yes)
            if kind:
                kb = kind_raw.setdefault(
                    (target, kind),
                    [_Bin() for _ in range(len(_BIN_EDGES) - 1)])
                kb[idx].n += 1
                kb[idx].yes += int(yes)
            if target == "existence":
                brier_sum += (p - (1.0 if yes else 0.0)) ** 2
                ece_bins[idx].n += 1
                ece_bins[idx].yes += int(yes)
                ece_pred[idx] += p
    fit = CalibrationFit(n=n)
    if n:
        fit.brier = round(brier_sum / n, 4)
        fit.ece = round(sum(
            (b.n / n) * abs(b.yes / b.n - ece_pred[i] / b.n)
            for i, b in enumerate(ece_bins) if b.n
        ), 4)
    for target in targets:
        fit.bins[target] = _isotonic(raw[target])
        fit.bin_counts[target] = [b.n for b in raw[target]]
        fit.overall[target] = round(totals[target].rate, 4)
    for key, bins in kind_raw.items():
        fit.kind_bins[key] = _isotonic(bins)
        fit.kind_bin_counts[key] = [b.n for b in bins]
    return fit


def apply_calibration(
    p: float,
    fit: CalibrationFit | None,
    *,
    kind: str | None = None,
    target: str = "existence",
) -> float:
    """Calibrated probability, or ``p`` unchanged without enough data."""
    if fit is None or fit.n < MIN_FIT_N or target not in fit.bins:
        return p
    idx = _bin_index(max(0.0, min(1.0, p)))
    if kind:
        counts = fit.kind_bin_counts.get((target, kind)) or []
        if counts and counts[idx] >= MIN_KIND_BIN_N:
            return fit.kind_bins[(target, kind)][idx]
    if fit.bin_counts[target][idx] >= MIN_BIN_N:
        return fit.bins[target][idx]
    # Sparse bin: shrink toward the overall measured rate rather than
    # trusting either the raw constant or a two-verdict bin.
    return round(0.5 * p + 0.5 * fit.overall[target], 4)


# --------------------------------------------------------------------------
# Confidence-word calibration per model/prompt (BO, LLM-AUDIT row 21)
#
# Model proposals carry words, never floats. The ask snapshot records
# provider/model/prompt_version/confidence_word at ask time; the user
# verdict closes the row. Fitting words per (model, prompt) is how
# "certain" from one cheap model earns a measured rate instead of a
# trusted one (BD: certain 11/11 + 7/7 for one worker, 0.81/0.91 for
# another; possible 0/3). Below MIN_WORD_FIT_N verdicts for a word the
# rate is None: no fake precision.
# --------------------------------------------------------------------------

MIN_WORD_FIT_N = 10
_WORD_YES = {"ratified", "accepted"}
_WORD_NO = {"rejected"}


def fit_confidence_words(entries: object) -> dict[tuple[str, str, str], dict]:
    """{(model, prompt_version, word): {n, yes, rate|None}} from ledger rows."""
    buckets: dict[tuple[str, str, str], _Bin] = {}
    for entry in entries or []:
        verdict, snapshot = _entry_parts(entry)
        if verdict not in _WORD_YES | _WORD_NO:
            continue
        word = str(snapshot.get("confidence_word") or "")
        if word not in {"certain", "likely", "possible", "guessing"}:
            continue
        key = (str(snapshot.get("model") or "unknown"),
               str(snapshot.get("prompt_version") or "unknown"), word)
        bucket = buckets.setdefault(key, _Bin())
        bucket.n += 1
        bucket.yes += int(verdict in _WORD_YES)
    return {
        key: {"n": b.n, "yes": b.yes,
              "rate": round(b.rate, 4) if b.n >= MIN_WORD_FIT_N else None}
        for key, b in sorted(buckets.items())
    }
