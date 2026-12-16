# Demo page: personal data removal agent

A one-page walkthrough of the [proof of concept](../poc/) for someone who will not run code. It shows the twelve mock broker sites one at a time (what the agent found, what it decided, exactly which fields it was allowed to send, and what the tracker saw at days 30, 60 and 90), how listings are scored, and the release gates. A toggle lowers the match threshold from 80 to 30 so you can watch the false-match gate fail.

**To view it:** open the live page at https://kglatt.github.io/ai-systems-projects/. It is published from `index.html` in this folder by [`.github/workflows/pages.yml`](../../../.github/workflows/pages.yml), which first runs `ci_check.py` and then publishes that one file and nothing else from the repo. You can also download `index.html` and open it in a browser. The page needs no server and no installs; it loads two Google fonts and falls back to system fonts without them.

## Where the numbers come from

Nothing on the page is typed in by hand except wording. `gen_data.py` runs the real proof of concept against its sandbox, once as designed and once with the match threshold broken on purpose, and writes everything the page shows to `data.json`: scores, statuses, approved fields, gates, self-tests and logged events. `build.py` embeds that file in `page.html` to produce `index.html`.

```
python3 gen_data.py   # re-run the proof of concept, rewrite data.json
python3 build.py      # embed data.json in page.html, write index.html
python3 ci_check.py   # confirm both files are current and the page is self-contained
```

CI runs `ci_check.py` on every change, so the page cannot drift from the proof of concept. It fails if `data.json` differs from a fresh run, if `index.html` is stale, if the page starts fetching from another host, or if the persona stops being synthetic. Python 3 and the standard library are enough.

## Sample data, and what this does not show

The person is the invented persona Jane Example and every site is a mock page served from the local machine. Nothing here touches the internet or any real person's data.

The agent is rules over simple pages, not a language model. The scripted user approves every request, which is the worst case for the agent's own checks. "User time per listing" is not measured, because it needs a real person. The twelve sites, the match weights and the removal times were written together, so this is a smoke test and not a benchmark. The design spec and the next steps are in the [project README](../README.md).
