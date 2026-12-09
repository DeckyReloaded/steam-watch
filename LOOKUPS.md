# lookups.json format (version 1)

`lookups.json` gives DeckyReloaded extra ways to find things in Steam's UI, so a Steam update can be fixed without a
loader release. The loader tries these ways first, then the ones built into it. It is data only: where to look and
what text to match. Nothing in it is run as code.

```json
{
  "format": 1,
  "lookups": {
    "toast-renderer": [
      { "find": "var", "match": { "of": "fn", "includes": "controller:`notification`,method:" }, "builds": ["esm"] }
    ]
  }
}
```

A lookup id (`route`, `toast-renderer`, `quick-access-menu`, `store-tab-count`, `toast-classes`, `vr-bar-button`,
`vr-bar`, `error-store`) maps to a list of ways. A way:

| Field | Meaning |
|---|---|
| `find` | `var` (module scope variable, ES modules Steam only), `export` (module export), `moduleByExport` (the module with a matching export), `scopeByVar` (the module scope with a matching variable, ES modules only), `module` (the module itself) |
| `match` | matcher for what `find` looks at |
| `minExports` | for `moduleByExport`: skip modules with fewer exports |
| `pick` | matcher: from the found module, take the first value that matches |
| `get` | from the result, take this property |
| `builds` | `webpack` and/or `esm`; without it the way is tried on both |

A matcher is either `{"keys": ["A", "B"]}` (an object with all these properties) or `of` plus exactly one of
`includes`, `regex` (JavaScript syntax), `equals`. `of` says what text to test: `fn` (a function's source), `type`
(source of its `type`), `render` (source of its `render`), `value` (a string value).

The loader drops any way that does not follow this format and keeps the rest. The watcher checks the format and that
every text and pattern in a way still appears in Steam's UI on the builds it is for.
