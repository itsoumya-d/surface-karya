# Notes: shapesurfacepayload

Adapts agent reply copy and quick-reply metadata into channel-specific UI surface payloads (`card`, `quick_reply`, or `speech`) for web, messaging, and voice channels with zero external dependencies.

## Design decisions

1. Strip markdown characters before stripping URLs in voice mode so wrapped links like `**https://example.com**` are removed completely, matching Python's exact execution order in `shape_surface_payload`.
2. Allocate non-nil slices and maps (`[]string{}`, `map[string]any{}`) for `actions` and `data` so JSON marshaling produces `[]` and `{}` rather than `null`, matching Python's `list` and `dict`.
3. Copy input `quickReplies` and `toolOutput` instead of aliasing caller memory, preventing accidental mutation of returned card payloads after the call returns.

## Interviewer questions

1. Q: Why not reject unknown channel strings with an error?
   A: The original Python `shape_surface_payload` treats any channel other than `voice` or `messaging` as the default `card` payload, and the Go port preserves exact parity with the reference behavior.
2. Q: Why does `voice` strip markdown markers before URLs instead of the reverse?
   A: If markdown delimiters stay attached to the end of a URL, `\S+` would remove them unevenly or leave stray markers behind; stripping `[*_`~]+` first ensures URL tokens and formatting match Python identically.
3. Q: What happens if `quickReplies` contains empty or whitespace-only entries on messaging?
   A: Blank entries are skipped before applying the three-action cap, so the limit counts only usable trimmed quick-reply buttons.
