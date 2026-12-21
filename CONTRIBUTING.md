# Contributing

Thanks for helping out! First-time contributors are welcome.

## Pick something to work on

- Look for issues labelled [`good first issue`](https://github.com/arfin-parween/one-slow-call/issues?q=is%3Aopen+label%3A%22good+first+issue%22) or [`help wanted`](https://github.com/arfin-parween/one-slow-call/issues?q=is%3Aopen+label%3A%22help+wanted%22). If there are none, open one with your idea or the bug you found.
- Comment on the issue before you start, so two people don't do the same work.
- For anything bigger than a small fix, wait for an answer before you write the code.

## Set up

You need Python 3.8 or newer. On Windows, use Git Bash for the commands below. If `python3` isn't found, use `python`, or the other way round. There's nothing to install. Fork the repo on GitHub, then:

```bash
git clone https://github.com/<your-username>/one-slow-call
cd one-slow-call
git switch -c my-change
```

## Check your change

The example has a broken version and a fixed one. Run the check on both, each time from the top folder of the repo.

The broken version:

```bash
cd examples/shop/before
python ../../../scripts/outagecheck.py --serve "python app.py --port {port}" \
  --dep 'SHIPPING_URL=stub:{"rate": 99}' \
  --request "GET /products" --request "GET /health" \
  --request 'POST /checkout {"sku": "LAMP", "qty": 1, "pincode": "302001"}'
```

You should see `BROKEN: one failing dependency (SHIPPING_URL) spread to the rest of the app`.

The fixed version:

```bash
cd examples/shop/after
python ../../../scripts/outagecheck.py --serve "python app.py --port {port}" \
  --dep 'SHIPPING_URL=stub:{"rate": 99}' \
  --request "GET /products" --request "GET /health" \
  --request 'POST /checkout {"sku": "LAMP", "qty": 1, "pincode": "302001"}'
```

You should see `OK`: the rest kept working and nothing hung.

Then run `git status` to confirm that only the files you meant to change have changed.

## Open a pull request

- Keep each PR to one fix or feature.
- Write `Fixes #<issue number>` in the description if it closes an issue.
- Say what you changed and paste the last lines of both checks.
- If you change an option or the output, update `SKILL.md` and `README.md` too.

## Guidelines

- A dependency can fail by being slow, refusing, erroring or sending nonsense. Test all of them, not only errors.
- The scripts use only what comes with Python. Please don't add dependencies.
- Keep it working on Windows, macOS and Linux.

## Where things are

| Path | What it is |
|---|---|
| `SKILL.md` | The instructions Claude follows |
| `scripts/outagecheck.py` | Breaks one dependency at a time and watches the other endpoints |
| `references/` | Details Claude reads when it needs them |
| `examples/shop` | The demo from the README |
| `evals/` | Test cases for the skill itself |
