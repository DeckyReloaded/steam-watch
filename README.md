# DeckyReloaded Steam UI watch

Warns [DeckyReloaded](https://github.com/DeckyReloaded) about Steam client updates before users run into them.

Every six hours a GitHub Actions workflow reads Valve's public client manifests for the Steam Deck stable and beta
channels. When the Steam UI package (`steamui_websrc_all`) changes, it downloads it, checks its SHA-256 against the
manifest, unpacks it and looks for every lookup DeckyReloaded makes into Steam's interface
([needles.json](needles.json)). It also tells which way the UI is built (webpack or Vite ES modules).

If a lookup is missing, the build type changed or Steam's web helper (CEF, package `webkit_steamrt_steamrt64`)
changed, the workflow opens an issue with a report. A new web helper needs a check on a device: no lookup can see a
change in its network or DevTools behaviour. The last result for each
channel is kept on branch `state`:

    https://raw.githubusercontent.com/DeckyReloaded/steam-watch/state/state.json

A lookup found in the source does not prove it works at runtime (the loader runs it on live modules), but a missing
one almost always means a broken feature.

For every lookup it finds, the watcher keeps the text around it. When a later Steam build lacks the lookup,
[repair.py](repair.py) looks for the place most like that text and carries the old match over to it. The issue lists
the guess, or says there is none. For lookups that say how the loader uses them (`lookup` in `needles.json`), the
guess also becomes a new way in [lookups.json](lookups.json) on a branch `repair/steam-…`, with a draft pull request.
It is never merged by itself: each way is tried on a device first. Draft pull requests need "Allow GitHub Actions to
create and approve pull requests" in the repository's settings; without it the issue still has the guess.
In trials (stable on webpack against beta on ES modules, and changes made up in the beta), it found every text that
had only changed form and made no guess for texts that were really gone.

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
