# MCP `/auto` endpoints — dual-source ("both") change

## What changed

`POST /api/mcp/context/auto` and `POST /api/mcp/answer/auto` can now route a question to **both** structured and unstructured sources at once, instead of always picking exactly one. This only happens when the question genuinely can't be fully answered from a single source (conservative detection — most questions still resolve to one source, unchanged).

**No schema fields were added or removed.** This is a behavioral change on existing optional fields, not a breaking schema change — but your consuming code likely has an implicit assumption ("exactly one context is populated") that no longer holds, and that's what needs updating.

---

## `POST /api/mcp/context/auto` — what to change

### Before
`source_used` was always `"structured"` or `"unstructured"`, and exactly one of `structured_context` / `unstructured_context` was non-null — the other was always `null`.

### Now
`source_used` can also be `"both"`. When it is, **both** `structured_context` and `unstructured_context` are populated simultaneously.

```json
{
  "question": "...",
  "workspace_id": "...",
  "source_used": "both",
  "routing_reasoning": "...",
  "routing_confidence": 0.82,
  "structured_context": { ... },
  "unstructured_context": { ... }
}
```

### What your code needs to do
- **Stop assuming `if structured_context: ... else: ...` (mutually exclusive).** Check each field for `null` independently: `structured_context` may be present, `unstructured_context` may be present, or (new) both may be present at once.
- Decide how you want to present a `"both"` response to your end user/LLM — e.g. show two separate answer sections (structured findings + document findings), since this backend does **not** synthesize them into one combined answer. That merge/reconciliation, if you want one, needs to happen on your side for now.
- No new fields to parse — `routing_reasoning`/`routing_confidence` behave the same as before, just describing the `"both"` decision when it applies.

---

## `POST /api/mcp/answer/auto` (SSE) — what to change

### Before
Exactly one `result` event ever arrived per stream (tagged `"source": "structured"` or `"source": "unstructured"`), then the stream ended.

### Now
When routing decides `"both"`, **two separate `result` events arrive in the same stream**, one per source (`"source": "structured"` and `"source": "unstructured"`), interleaved with their respective `step`/`token` events. The stream still ends the same way (connection closes / sentinel behavior unchanged).

### What your code needs to do
- **Don't assume "the first `result` event means the stream is done."** If you were closing/finalizing on the first `result` event, change that to only finalize on stream-close, and collect `result` events into a list/map keyed by `source` instead of a single variable.
- `token` events (used to stream the unstructured answer's text) are still only emitted for the unstructured branch — if both are running, expect `token` events interleaved with the structured branch's `step` events (SQL generation progress etc.). Key everything off each event's own `"type"`/`"source"` field, not arrival order.
- `routing` event's `"source"` field can now be `"both"` — if you display routing info to the user, handle that value.
- Error handling is unchanged: an `error` event can still occur for either branch independently; a failure in one branch doesn't necessarily mean the other branch failed too.

---

## Not changed / not implemented yet

- No cross-influence between the two sources yet — when `"both"` fires, structured and unstructured context are generated **completely independently**, run in parallel. (A later phase will make one source's result inform the other's retrieval; not part of this change.)
- No combined/synthesized answer — you'll always get two separate blocks, never one merged answer, by design.
- `"both"` should be rare — detection is intentionally conservative. If you're seeing it fire on questions that clearly only need one source, that's worth flagging back for prompt tuning rather than something to work around on your end.
