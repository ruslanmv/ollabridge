# Bound inference requests

Use the optional Python adapter for a single authorized, text-only OpenAI-compatible
request. The existing gateway and unconstrained alias behavior stay unchanged.
A trusted caller constructs the binding from the approved task profile, the
user's exact model pin and a server-owned inventory. Never accept inventory,
provider permissions, credentials or URLs from the chat request. The upstream
controller still checks data class, grant validity, spend and prompt tokens.
The binding carries the remaining **output** tokens and remaining time in ms.
Workspace-scoped or classified policies require a separate attestor and are
ineligible in this pilot.

## Explain a snapshot

Save this synthetic example as `binding.json` and run
`ollabridge route explain local-private --binding binding.json --json`.
The command reads policy and inventory without a model-list request,
credential lookup or provider probe.

```json
{
  "profile": "local-private",
  "request_id": "request-1",
  "attempt_id": "attempt-1",
  "model": "fixture:1",
  "permitted_providers": ["local"],
  "local_only": true,
  "timeout_ms": 2000,
  "remaining_tokens": 64,
  "inventory": [
    {
      "provider": "local",
      "models": ["fixture:1"],
      "features": ["streaming"],
      "url": "http://127.0.0.1:11434/v1/chat/completions"
    }
  ]
}
```

Local requires a literal loopback address. Review the process listening there
and its own routing policy. The client cannot attest where that process
performs inference. Hosted providers require explicit permission, TLS and
`local_only=false`. Redirects and environment proxies are disabled.

## Consume a decision

Create `BoundChat(binding, credential=lookup)` from
`ollabridge.policies.bound`. Use a trusted synchronous lookup that returns
only the selected backend's credential or None. Leave credentials out of
the snapshot. Inspect `explain()` for eligibility, then call
`await chat.chat(messages)` for the unwrapped chat response. For
`streaming=true`, use `async with contextlib.aclosing(chat.stream(messages))`
and iterate the stream inside the block. Closing or cancelling stops
consumption and closes the response. A partial failure raises
`Unavailable("interrupted")`. Discard partial answers before any new request.

Read `chat.receipts` separately. Each attempt records a provider ID and
its own attempt ID. The observed model is set only when the response confirms
the pin. Unknown usage stays null. No prompt, response body, token secret,
URL or upstream error text belongs in these records. Only a connection
failure before sending can advance to an explicitly permitted alternative.
Never fall through to ordinary gateway selection on an unavailable bound
route. Disable this adapter and restore the reviewed policy to roll back.

Run `python -m pytest -q tests/test_local_only_route.py` with development
dependencies. All inference traffic in the test uses in-memory doubles.
