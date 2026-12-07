#!/bin/sh
set -eu
repo=/opt/tutor/repo
cd "$repo"

# Keep manual releases and timer runs from rebuilding the same SQLite services.
exec 9>/run/lock/tutor-maximus-release.lock
flock -n 9 || exit 0

owner=$(stat -c %U "$repo/.git")
repo_git() {
    if [ "$(id -un)" = "$owner" ]; then
        git "$@"
    else
        runuser -u "$owner" -- git -C "$repo" "$@"
    fi
}
compose() {
    docker compose -p tutor -f deploy/ec2.yaml "$@"
}

repo_git fetch --quiet origin main
revision=$(repo_git rev-parse FETCH_HEAD)
marker=/opt/tutor/deployed-revision
if [ -f "$marker" ] && [ "$(cat "$marker")" = "$revision" ]; then
    exit 0
fi
if [ "$(repo_git branch --show-current)" != main ]; then
    echo "Deployment requires the main branch." >&2
    exit 1
fi
repo_git diff --quiet
repo_git diff --cached --quiet
repo_git merge --ff-only "$revision"
test "$(repo_git rev-parse HEAD)" = "$revision"
compose config --quiet
compose build math
compose up -d --wait --wait-timeout 180
printf '%s\n' "$revision" > "$marker.new"
mv "$marker.new" "$marker"
