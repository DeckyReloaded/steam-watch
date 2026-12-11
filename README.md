# DeckyReloaded Steam UI watch

Warns [DeckyReloaded](https://github.com/DeckyReloaded) about Steam client updates before users run into them.

Every six hours a GitHub Actions workflow reads Valve's public client manifests for the Steam Deck stable and beta
channels. When the Steam UI package (`steamui_websrc_all`) changes, it downloads it, checks its SHA-256 against the
manifest, unpacks it and looks for every lookup DeckyReloaded makes into Steam's interface
([needles.json](needles.json)). It also tells which way the UI is built (webpack or Vite ES modules).

If a lookup is missing or the build type changed, the workflow opens an issue with a report. The last result for each
channel is kept on branch `state`:

    https://raw.githubusercontent.com/DeckyReloaded/steam-watch/state/state.json

A lookup found in the source does not prove it works at runtime (the loader runs it on live modules), but a missing
one almost always means a broken feature.

The same workflow watches Decky Loader, `decky-frontend-lib` and the npm packages `@decky/ui` and `@decky/api`
([upstream.py](upstream.py)): new commits on the default branch, new and moved branches, new tags, new or updated open
pull requests, new versions. When anything is new it opens an issue to review; what DeckyReloaded takes and why is
recorded in its `docs/upstream.md`. Its last state is in the same `state.json`, under `upstream`.

Run it locally (Python 3.14, standard library only):

    python watch.py --state state.json --report report.md
    python upstream.py --state state.json --report upstream.md
    python -m unittest discover -s tests

## License

MIT. See [LICENSE](LICENSE).
