from typing import NotRequired, TypedDict


class RequestContext(TypedDict, total=False):
    headers: dict[str, str]
    cookies: dict[str, str]
    body: str | None


class ScanVectorRequired(TypedDict):
    source: str
    url: str
    method: str
    location: str
    name: str
    value: str


class ScanVectorExtra(TypedDict, total=False):
    request_context: RequestContext


class ScanVector(ScanVectorRequired, ScanVectorExtra):
    pass


class CleanedVectorRequired(TypedDict):
    original_value: str
    cleaned_value: str


class CleanedVectorExtra(TypedDict, total=False):
    clean_steps: list[dict]


class CleanedVector(ScanVector, CleanedVectorRequired, CleanedVectorExtra):
    pass


NormalizedCandidates = list[str]


class FingerprintResult(TypedDict):
    value: str
    type: str
    confidence: str
    risk_level: str
    subtype: str | None
    gadget_detected: bool
    gadget_hints: list[str]
    all_candidates: dict[str, int]


class ExploitResult(TypedDict):
    exploitable: bool
    exploit_type: str | None
    score: int
    severity: str
    evidence: str
    suggested_probe: str
    notes: str


class ConfirmedExploitResultExtra(TypedDict, total=False):
    replay_note: str
    observations: list[str]


class ConfirmedExploitResult(ExploitResult, ConfirmedExploitResultExtra):
    pass


class MutationVectorRequired(TypedDict):
    source: str
    url: str
    method: str
    location: str
    name: str
    value: str
    original_value: str
    cleaned_value: str
    encoding_chain: list[str]


class MutationVectorExtra(TypedDict, total=False):
    request_context: RequestContext
    clean_steps: list[dict]
    transform_chain: list[dict]
    slot_value: str


class MutationVector(MutationVectorRequired, MutationVectorExtra):
    pass


class MutationPayloadCore(TypedDict):
    type: str
    chain: str | None
    command: str | None
    payload: str
    payload_urlencoded: str
    location: str
    name: str
    url: str
    method: str
    encoding: str
    encoding_chain: list[str]


class MutationPayloadExtra(TypedDict, total=False):
    payload_raw: str
    note: str
    request_context: RequestContext
    transform_chain: list[dict] | None
    slot_value: str | None
    function: str  # sink function the command runs through (PHP phpggc: system/exec/passthru/unlink)


class MutationPayload(MutationPayloadCore, MutationPayloadExtra):
    pass


class MutationErrorRequired(TypedDict):
    error: str
    hint: str


class MutationErrorExtra(TypedDict, total=False):
    command: str


class MutationError(MutationErrorRequired, MutationErrorExtra):
    pass


Mutation = MutationPayload | MutationError
Mutations = list[Mutation]


class HttpProbeSample(TypedDict):
    status: int
    elapsed_sec: float
    length: int
    body_sample: str


class ReplaySkipped(TypedDict):
    url: str | None
    location: str | None
    name: str | None
    payload_type: str | None
    skipped: bool
    reason: str
    signal: str
    payload_sent: NotRequired[bool]   # Bug R: mutated request timed out AFTER it was sent
    sent_value: NotRequired[str]      # set together with payload_sent: what went into the slot


class ReplaySuccess(TypedDict):
    url: str
    method: str
    location: str
    name: str
    payload_type: str | None
    baseline: HttpProbeSample
    mutated: HttpProbeSample
    control: dict | None
    indicators: list[str]
    signal: str
    # The exact value placed in the slot (cookie/header/param/body) after rebuilding the original
    # encoding — what the app reads, e.g. `O:32:"Monolog\…"` in `r`, not the mutation's base64
    # storage form (2026-12-10). url_param/form values are additionally %-encoded on the wire.
    sent_value: str


ReplayResult = ReplaySkipped | ReplaySuccess


class AnalyzeVectorSummary(TypedDict):
    url: str
    method: str
    location: str
    name: str
    original_value: str


class AnalyzeEntry(TypedDict):
    vector: AnalyzeVectorSummary
    normalized: NormalizedCandidates
    fingerprint: FingerprintResult
    exploit_analysis: ExploitResult
    mutations: Mutations


class AssessEntry(TypedDict):
    exploit_analysis: ConfirmedExploitResult
    mutation: Mutation
    replay: ReplayResult
