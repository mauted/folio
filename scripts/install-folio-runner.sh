#!/usr/bin/env bash
# One-time, on mautedpc: a self-hosted runner for mauted/folio, so that a push to main deploys Folio
# (.github/workflows/deploy.yml). Its own folder (~/actions-runner-folio) and user service, beside the other
# runners there, which it leaves alone.
#   bash scripts/install-folio-runner.sh            (a registration token from `gh`, signed in to GitHub)
#   RUNNER_TOKEN=… bash scripts/install-folio-runner.sh
set -euo pipefail
export PATH="$HOME/.local/bin:/usr/local/bin:$PATH"

REPO="mauted/folio"
RUNNER_NAME="${RUNNER_NAME:-mautedpc-folio}"
LABELS="self-hosted,linux,mautedpc,folio"
RUNNER_DIR="${HOME}/actions-runner-folio"
UNIT="github-actions-runner-folio.service"

TOKEN="${RUNNER_TOKEN:-$(gh api -X POST "repos/${REPO}/actions/runners/registration-token" --jq .token)}"

mkdir -p "$RUNNER_DIR"
cd "$RUNNER_DIR"
if [[ ! -f ./config.sh ]]; then
  ver="$(curl -fsSL https://api.github.com/repos/actions/runner/releases/latest \
    | python3 -c 'import sys,json; print(json.load(sys.stdin)["tag_name"].lstrip("v"))')"
  tarball="actions-runner-linux-x64-${ver}.tar.gz"
  curl -fsSL -o "$tarball" "https://github.com/actions/runner/releases/download/v${ver}/${tarball}"
  tar xzf "$tarball"
  rm -f "$tarball"
fi

./config.sh --unattended --url "https://github.com/${REPO}" --token "$TOKEN" \
  --name "$RUNNER_NAME" --labels "$LABELS" --work _work --replace

UNIT_DIR="${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user"
mkdir -p "$UNIT_DIR"
cat > "$UNIT_DIR/$UNIT" <<UNITFILE
[Unit]
Description=GitHub Actions Runner (folio)
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
WorkingDirectory=%h/actions-runner-folio
ExecStart=%h/actions-runner-folio/run.sh
Restart=always
RestartSec=10
KillMode=control-group
KillSignal=SIGINT
TimeoutStopSec=5min

[Install]
WantedBy=default.target
UNITFILE

systemctl --user daemon-reload
systemctl --user enable --now "$UNIT"
loginctl enable-linger "$USER" 2>/dev/null || true
systemctl --user --no-pager status "$UNIT" | head -12
echo folio_runner_ok
