# Operations

EC2 checkout: `/opt/tutor/repo`. Compose project `tutor` (`deploy/ec2.yaml`), ports 8765 (proof) and 8766 (Python). State: `/opt/tutor/data` and `/opt/tutor/python-data`. Env files: `/opt/tutor/service.env` and `/opt/tutor/asia.env`. Caddy terminates HTTPS. Sign-in is done by the app on port 8765, which forwards `/python/*` to the Python service.

## Release

Push to `main`. A timer runs `deploy/update.sh` every five minutes: it fast-forwards, builds, waits for both containers to be healthy, then records the revision in `/opt/tutor/deployed-revision`. Nothing on the server runs the tests, so only push a revision that passed locally. Roll back with `git revert` and push.

A revert that takes a service out of `deploy/ec2.yaml` (for example `mathloop`) does not stop its container: `update.sh` starts what the file lists and leaves the rest running on the old image. Remove it by hand after the reverted revision is deployed. Its database file stays in `/opt/tutor/data`.

```sh
sudo docker compose -p tutor -f /opt/tutor/repo/deploy/ec2.yaml up -d --wait --remove-orphans
```

```sh
sudo systemctl start tutor-update.service                              # release now
sudo journalctl -u tutor-update.service -n 60 --no-pager
sudo cat /opt/tutor/deployed-revision
sudo docker compose -p tutor -f /opt/tutor/repo/deploy/ec2.yaml ps
```

If `main` was force-pushed, realign the checkout first: `git -C /opt/tutor/repo fetch origin main && git -C /opt/tutor/repo reset --hard origin/main`.

First-time install of the timer:

```sh
cd /opt/tutor/repo
sudo install -m 0644 deploy/tutor-update.service deploy/tutor-update.timer /etc/systemd/system/
sudo systemctl daemon-reload && sudo systemctl enable --now tutor-update.timer
```

## Sign-in release: what changed

- `/` is the sign-in page for everyone. After sign-in it lists that account's courses. The workspace moved to `/workspace`; the Python course is at `/python/`.
- The app on 8765 forwards `/python/*` to the Python service. `deploy/ec2.yaml` sets `PYTHON_TUTOR_URL` on `math` and `TUTOR_GATEWAY=1` on `python`, and the `python` health check is now `/health`. The workspace account works with `/opt/tutor` as it is; the learner account needs the password line below.
- The program files are now `python_tutor.py` and `python_tutor.html`. Data is untouched: same volumes, same database files (`asia_tutor.sqlite3` keeps its name), same env files. `ASIA_TUTOR_DB` is still read; `PYTHON_TUTOR_DB` is the new name and wins when both are set.
- Everyone signs in again once: named sessions are kept in a new table, `account_sessions`. The old `sessions` table is not changed, so the earlier release still runs on the same database after a rollback.
- Add `TUTOR_LEARNER_PASSWORD=<long random value>` to `/opt/tutor/service.env`, then recreate the containers (see Model and env changes). Until it is set the learner cannot sign in at all: the site has a password, so the learner account has none and is refused. Changing a password signs out every session opened with the old one.
- Caddy is not changed by a release. Until the step below is done, `/asia/` still asks for the old basic-auth password and then lands on `/`, and anyone holding that password can still reach the Python service directly by sending an `X-Tutor-Gateway` header. To close that now, add the same line `TUTOR_GATEWAY_KEY=<long random value>` to both `/opt/tutor/service.env` and `/opt/tutor/asia.env` and recreate the containers: the Python service then answers only requests carrying that value. Set it in both files or in neither; in `asia.env` alone it shuts the course.

Apply the new Caddy config by hand (it drops basic auth, sends `/asia` and `/asia/*` to `/`, and no longer serves the `/asia/materials/` file browser):

```sh
cd /opt/tutor/repo
sudo cp /etc/caddy/Caddyfile /etc/caddy/Caddyfile.before-sign-in
sudo cp deploy/Caddyfile.ec2 /etc/caddy/Caddyfile
sudo caddy validate --config /etc/caddy/Caddyfile
sudo systemctl reload caddy
curl -sI https://tutor.rexmaximus.click/asia/ | head -n 3    # expect 302 and location: /
```

## Accounts

`/` is the sign-in page. `service.env` sets the accounts: `TUTOR_OWNER_NAME` (default `maxwell`) with `TUTOR_PASSWORD` opens the workspace; `TUTOR_LEARNER_NAME` (default `asia`) with `TUTOR_LEARNER_PASSWORD` opens the Python course. Without `TUTOR_LEARNER_PASSWORD` the learner cannot sign in. `TUTOR_ACCOUNTS` replaces both with a JSON list of `{"name","password","space"}`, space `workspace` or `python`. Wrong passwords are counted per caller address and name, ten a minute.

A `TUTOR_ACCOUNTS` row may add `"courses"`, a list of lesson-loop courses (`python`, `proofs290`); without it a `workspace` account gets `proofs290` and a `python` account gets `python`. The list decides which of `/python/` and `/course/<id>/` the account opens and which lesson courses its list shows; the space decides only whether it has the chat workspace.

## Math 290 lesson loop

Service `mathloop` in `deploy/ec2.yaml`, port 8767: the Python course's program started with `TUTOR_COURSE=proofs290`. The app on 8765 forwards `/course/proofs290/*` to it (`MATH_LOOP_URL` on `math`) for accounts that have the course; the owner's list shows it first and the older pages as "chat workspace". It reads `/opt/tutor/service.env` (model key, and `TUTOR_GATEWAY_KEY` if set) and writes one new file, `/opt/tutor/data/proofs290_loop.sqlite3`, and its `proofs290_loop-before-reset-<time>.sqlite3` copies. It never opens `workspace.sqlite3`, `grading.sqlite3` or `asia_tutor.sqlite3` and refuses to start if `TUTOR_COURSE_DB` names one of them. `math` does not depend on it: if it is down, only that course is unavailable. `scripts/backup.py /opt/tutor/data ...` copies its file with the others. To start it over: sign in as the owner and `POST /course/proofs290/reset` with `{"turns": n}`. Proofs are graded by the model alone; the estimates are for planning practice and are not calibrated.

The Python service runs with `TUTOR_GATEWAY=1` and sends every caller that did not come through the app to `/`. `deploy/Caddyfile.ec2` is the matching Caddy config (no basic auth, `/asia` redirects to `/`); the commands to apply it are above.

## Model and env changes

Every role defaults to `deepseek-v4-pro`. A `DEEPSEEK_MODEL` line in an env file overrides it for that service. Env edits apply only when the containers are recreated:

```sh
sudo grep -n '^DEEPSEEK_.*MODEL' /opt/tutor/service.env /opt/tutor/asia.env
sudo docker compose -p tutor -f /opt/tutor/repo/deploy/ec2.yaml up -d --wait
```

If image reading fails after a model change, set `DEEPSEEK_VISION_MODEL` in `service.env` to a model that accepts images.

## Backup and restore

`scripts/backup.py SOURCE DESTINATION` copies a data directory with SQLite's backup API. Run it with the containers stopped. Backups hold private learner records.

```sh
sudo systemctl stop tutor-update.timer
sudo docker compose -p tutor -f /opt/tutor/repo/deploy/ec2.yaml stop
stamp=$(date -u +%Y%m%dT%H%M%SZ)
sudo python3 /opt/tutor/repo/scripts/backup.py /opt/tutor/data /opt/tutor/backups/$stamp/data
sudo python3 /opt/tutor/repo/scripts/backup.py /opt/tutor/python-data /opt/tutor/backups/$stamp/python-data
sudo docker compose -p tutor -f /opt/tutor/repo/deploy/ec2.yaml start
sudo systemctl start tutor-update.timer
```

To give the Python tutor to someone from question 1, sign in as the learner and send `POST /python/reset` with `{"turns": n}`, where n is the number of saved answers. The old file stays in `python-data` as `asia_tutor-before-reset-<time>.sqlite3`.

Restore (containers and timer stopped):

```sh
sudo mv /opt/tutor/data /opt/tutor/data.aside
sudo cp -a /opt/tutor/backups/STAMP/data /opt/tutor/data
sudo chown -R 10001:10001 /opt/tutor/data
```

## Notes

- New code adds tables and alters none, so rolling the proof tutor back is safe. Rolling the Python tutor back is also safe, but the older release may skip or repeat one entrance task.
- If the proof tutor ran on older code for a while, copy that period's evidence into the ledger afterwards. It adds only missing rows:

  ```sh
  sudo docker compose -p tutor -f /opt/tutor/repo/deploy/ec2.yaml exec math python -c "from tutor import config, math_evidence; from tutor.db import Store; print(math_evidence.backfill(Store(config.DATA, recover=False)))"
  ```

- `scripts/ingest_course.py` writes to the proof tutor's store and calls the model. Stop the containers before running it against `/opt/tutor/data`.
- `python3 /opt/tutor/repo/scripts/eval_predictions.py /opt/tutor/data/workspace.sqlite3 --course math290` is read-only and prints aggregate scores only.
