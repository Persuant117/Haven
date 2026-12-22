# Portfolio reference only: original staging inputs are intentionally omitted. Do not run as an installer.
function Add-NativeVideoDiagnostics([string]$Source) {
    function Replace-Once([string]$Text, [string]$Before, [string]$After) {
        if ([regex]::Matches($Text, [regex]::Escape($Before)).Count -ne 1) {
            throw 'Native-video diagnostic overlay no longer matches the reviewed filter.'
        }
        $Text.Replace($Before, $After)
    }

    $Source = $Source.Replace([string][char]13, '')
    $Source = Replace-Once $Source 'from pathlib import Path' @'
from pathlib import Path
from pydantic import BaseModel, Field
'@
    $Source = Replace-Once $Source "class Filter:" @'
class Filter:
    class Valves(BaseModel):
        native_video_diagnostics: bool = Field(
            default=False,
            description="Temporarily report native-video counts and fixed diagnostic categories.",
        )

    def __init__(self):
        self.valves = self.Valves()

    @staticmethod
    def _diagnostic(stage, **fields):
        print("[Haven video diag] " + json.dumps({"stage": stage, **fields}), flush=True)
'@
    $gates = @'
        if body.get("model") not in MODEL_IDS:
            return body
        if not (__user__ or {}).get("id"):
            return body
'@
    $Source = Replace-Once $Source $gates @'
        diagnostics = self.valves.native_video_diagnostics
        if diagnostics:
            messages_for_counts = body.get("messages")
            if not isinstance(messages_for_counts, list):
                messages_for_counts = []
            model_pass = body.get("model") in MODEL_IDS
            auth_pass = bool((__user__ or {}).get("id"))
            self._diagnostic(
                "request",
                model_gate="pass" if model_pass else "fail",
                auth_gate="pass" if auth_pass else "fail",
                tool_calls=sum(
                    len(m["tool_calls"]) for m in messages_for_counts
                    if isinstance(m, dict) and m.get("role") == "assistant"
                    and isinstance(m.get("tool_calls"), list)
                ),
                tool_results=sum(
                    m.get("role") == "tool" for m in messages_for_counts if isinstance(m, dict)
                ),
            )
        if body.get("model") not in MODEL_IDS:
            return body
        if not (__user__ or {}).get("id"):
            return body
'@
    $Source = Replace-Once $Source '        if not references:' @'
        if diagnostics:
            self._diagnostic(
                "selection",
                uploaded=len(uploaded),
                requested=len(requested),
                selected=len(references),
                category="references_selected" if references else "no_video_references",
            )
        if not references:
'@
    $Source = Replace-Once $Source '        count = 0' @'
        count = 0
        if diagnostics:
            failures = {"resolution_failed": 0, "read_or_encode_failed": 0}
'@
    $Source = Replace-Once $Source '            try:' @'
            try:
                if diagnostics:
                    failure_category = "resolution_failed"
'@
    $Source = Replace-Once $Source '                encoded = base64.b64encode(path.read_bytes()).decode("ascii")' @'
                if diagnostics:
                    failure_category = "read_or_encode_failed"
                encoded = base64.b64encode(path.read_bytes()).decode("ascii")
'@
    $Source = Replace-Once $Source '            except Exception as error:' @'
            except Exception as error:
                if diagnostics:
                    failures[failure_category] += 1
'@
    Replace-Once $Source '        body["messages"] = [*cleaned, {"role": "user", "content": parts}]' @'
        body["messages"] = [*cleaned, {"role": "user", "content": parts}]
        if diagnostics:
            self._diagnostic(
                "delivery",
                uploaded=len(uploaded),
                requested=len(requested),
                selected=len(references),
                supplied=count,
                **failures,
            )
'@
}
