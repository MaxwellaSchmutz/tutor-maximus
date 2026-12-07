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
