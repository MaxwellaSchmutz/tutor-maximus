# Operating the tutoring server

The public repository contains the application and deployment source. EC2 uses the checkout at /opt/tutor/repo, the Compose project tutor and local service ports 8765 and 8766. The EC2 stack mounts the proof tutor's state from /opt/tutor/data and the Python tutor's state from /opt/tutor/python-data. Private course files are provisioned under /opt/tutor/materials. The service.env and asia.env files belong to the server operator. Caddy terminates HTTPS and authenticates access to the Python workspace.

## Release a local change

Develop and test against a local workspace. Commit the public source and push to main. The server checks the latest main commit every five minutes. It accepts a fast-forward change, builds the shared application image and waits for both containers to become healthy. Only then does it atomically record the deployed Git revision in /opt/tutor/deployed-revision. A failed build or health check leaves that revision pending for the next run. Review access to main carefully because changes to this branch are deployed to your server.

Install or refresh the units on EC2:

~~~sh
cd /opt/tutor/repo
sudo install -m 0644 deploy/tutor-update.service deploy/tutor-update.timer /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now tutor-update.timer
sudo systemctl start tutor-update.service
~~~

Inspect the deployed release and recent update output:

~~~sh
cat /opt/tutor/deployed-revision
sudo systemctl list-timers tutor-update.timer
sudo journalctl -u tutor-update.service -n 60 --no-pager
sudo docker compose -p tutor -f /opt/tutor/repo/deploy/ec2.yaml ps
~~~

Use git revert on a faulty commit, test the revert locally and push it to main. The server then deploys the revert as a new release. SQLite schema changes need their own compatible rollback and backup plan. Before changing schemas, snapshot the persistent state and verify that it restores in a separate workspace. Caddy configuration, authentication secrets and systemd unit changes are host configuration and require explicit operator installation or reload.

## Model settings

Every model role defaults to `deepseek-v4-pro`. The proof tutor reads /opt/tutor/service.env and the Python tutor reads /opt/tutor/asia.env. A `DEEPSEEK_MODEL` line in either file overrides the default for that service, so a file that still names an older model keeps that service on it. Check both files before a release that changes the default. `DEEPSEEK_COORDINATOR_MODEL`, `DEEPSEEK_FLASH_MODEL` and `DEEPSEEK_VISION_MODEL` override one role each and fall back to `DEEPSEEK_MODEL` when unset or blank.

~~~sh
sudo grep -n '^DEEPSEEK_.*MODEL' /opt/tutor/service.env /opt/tutor/asia.env
~~~

The updater runs only when main has a new revision, so an edit to an env file alone is not applied until the containers are recreated:

~~~sh
sudo docker compose -p tutor -f /opt/tutor/repo/deploy/ec2.yaml up -d --wait
~~~

Every call that attaches an image uses `DEEPSEEK_VISION_MODEL`. Image input on `deepseek-v4-pro` was confirmed by one live call with a synthetic image. If handwriting or scanned pages start failing after a model change, set `DEEPSEEK_VISION_MODEL` in service.env to a model that accepts images and recreate the containers. No code change is needed. Each call's model name is recorded in the `ai_calls` table of the service's database.

## Back up before a release

`scripts/backup.py SOURCE DESTINATION` copies a data directory with SQLite's backup API and checks each copy. It copies the proof tutor's `workspace.sqlite3`, `grading.sqlite3`, `files/` and `private_imports/`, and the Python tutor's `asia_tutor.sqlite3`, whichever are present. The destination must not exist and must be outside the source. Run it with the containers stopped. It needs only Python 3 on the host.

~~~sh
sudo systemctl stop tutor-update.timer
sudo docker compose -p tutor -f /opt/tutor/repo/deploy/ec2.yaml stop
stamp=$(date -u +%Y%m%dT%H%M%SZ)
sudo python3 /opt/tutor/repo/scripts/backup.py /opt/tutor/data /opt/tutor/backups/$stamp/data
sudo python3 /opt/tutor/repo/scripts/backup.py /opt/tutor/python-data /opt/tutor/backups/$stamp/python-data
sudo docker compose -p tutor -f /opt/tutor/repo/deploy/ec2.yaml start
sudo systemctl start tutor-update.timer
~~~

The copy of the script in a checkout older than this revision accepts only the proof tutor's directory. Before the first release that includes this revision, copy /opt/tutor/python-data with `sudo cp -a` instead, while the containers are stopped. Without Python on the host, `sudo cp -a` of both directories while the containers are stopped is also a consistent copy.

A backup holds private learner records. Keep it readable by root only and do not copy it off the host unencrypted.

To restore, stop the timer and the containers, move the current directory aside, copy the backup into its place, give it back to the container user, and start again:

~~~sh
sudo mv /opt/tutor/data /opt/tutor/data.aside
sudo cp -a /opt/tutor/backups/STAMP/data /opt/tutor/data
sudo chown -R 10001:10001 /opt/tutor/data
~~~

## Releasing the shared-core revision

This revision adds tables and changes no existing table. Its first start does more than usual, once:

- It creates the core tables in both databases (`core_meta`, `course_profiles`, the `kg_*` tables, `lm_observations`, `lm_events`, and `drafts` and `hints` in the Python tutor's file).
- It installs the reviewed Math 290 and Python course maps.
- It copies existing evidence into the ledger. The proof tutor records the marker `lm_backfill_v1` and the Python tutor `asia_backfill_v1` in `core_meta`; a later start does not repeat the copy.
- It queues again every source map left `interrupted`. That makes model calls in the background for the unfinished parts only.

Steps, in order:

1. On the development machine, run the full offline suite and `python scripts/demo.py --scenario all`. Both must pass. Record the counts in docs/RELIABILITY.md.
2. If the model settings changed since the last live check, run `python tests/live_vision_model.py` once with the real key and note whether the image was accepted. The script is tracked and is not collected by pytest.
3. On the server, back up /opt/tutor/data and /opt/tutor/python-data as above, and check the model lines in both env files.
4. Fast-forward main to the reviewed revision and push. Nothing on the server runs the tests, so main must only receive a revision that passed step 1.
5. Watch the release and confirm both services answer:

~~~sh
sudo journalctl -u tutor-update.service -f
cat /opt/tutor/deployed-revision
curl -fsS http://127.0.0.1:8765/health
curl -fsS http://127.0.0.1:8766/state > /dev/null && echo python-ok
~~~

6. Open each workspace once, confirm the saved work is where it was left, and open "Why this?" in the proof tutor to confirm the learner model answers.

Rolling back with `git revert` remains valid for the proof tutor: the older code ignores the added tables and its own tables were not altered.

For the Python tutor the table is unchanged too, but the older release reads its latest `turns` row differently: it serves entrance task number (row count) for the first four rows and after that unpacks the latest row's `practice`. Rows written by this release keep that entry in every row (the next entrance task, the generated exercise, or an empty placeholder while an exercise is pending), so the older `/state`, which is the container health check, answers on them. Two differences remain after such a rollback and neither loses a row: if a syntax drill or an unaided recheck was interleaved before the fourth row, the older release picks the entrance task by row count and so skips or repeats one; and a placeholder row shows an exercise with an empty prompt until one answer is submitted. If either matters, restore the Python tutor's pre-upgrade backup instead and accept losing the turns since. Restore the proof tutor from backup only if data was damaged.

Work done while the older code is deployed goes only to the older tables. When the newer code is released again, the Python tutor copies those turns into the ledger at its next start. The proof tutor does not: its copy runs once, guarded by the marker. Run it again by hand after such a window. It adds only the rows that are missing and prints counts, never content:

~~~sh
sudo docker compose -p tutor -f /opt/tutor/repo/deploy/ec2.yaml exec math python -c "from tutor import config, math_evidence; from tutor.db import Store; print(math_evidence.backfill(Store(config.DATA, recover=False)))"
~~~

`recover=False` matters: this command runs inside the live container, and opening the store with its default crash recovery would mark the running server's own queued and running jobs as interrupted. The same backfill also brings the ledger into line with the older tables where an attempt's independence was withdrawn there without a ledger event. It appends events and rewrites nothing.

`scripts/ingest_course.py` writes to the same store as the proof tutor and calls the model. Stop the containers before running it against /opt/tutor/data. It opens the store without crash recovery, so a running server's work is not marked interrupted, but two processes mapping the same sources is not supported.

## Read-only checks on the server

`scripts/eval_predictions.py` opens a database read-only and prints aggregate scores only, never observations:

~~~sh
python3 /opt/tutor/repo/scripts/eval_predictions.py /opt/tutor/data/workspace.sqlite3 --course math290
python3 /opt/tutor/repo/scripts/eval_predictions.py /opt/tutor/python-data/asia_tutor.sqlite3
~~~

It reports `insufficient_data` until a database holds at least 20 scored predictions, and it exits 2 when the file is missing or unreadable. It imports the `tutor` package from the checkout, which uses the standard library only for this path.
