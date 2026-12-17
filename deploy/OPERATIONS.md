# Operations

EC2 checkout: `/opt/tutor/repo`. Compose project `tutor` (`deploy/ec2.yaml`), ports 8765 (proof) and 8766 (Python). State: `/opt/tutor/data` and `/opt/tutor/python-data`. Env files: `/opt/tutor/service.env` and `/opt/tutor/asia.env`. Caddy terminates HTTPS and password-protects `/asia/`.

## Release

Push to `main`. A timer runs `deploy/update.sh` every five minutes: it fast-forwards, builds, waits for both containers to be healthy, then records the revision in `/opt/tutor/deployed-revision`. Nothing on the server runs the tests, so only push a revision that passed locally. Roll back with `git revert` and push.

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

To give the Python tutor to someone from question 1, send `POST /asia/reset` with `{"turns": n}`, where n is the number of saved answers. The old file stays in `python-data` as `asia_tutor-before-reset-<time>.sqlite3`.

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
