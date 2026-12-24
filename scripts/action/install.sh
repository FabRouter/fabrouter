#!/usr/bin/env bash
# Installs FabRouter from this action's own folder into a private environment, so the version checked is the version
# of the action and the job's own Python packages stay as they are.
set -euo pipefail

if [ "$RUNNER_OS" = "Windows" ]; then
  echo "::error::The FabRouter action runs on Linux and macOS. Use runs-on: ubuntu-latest."
  exit 1
fi
if [ "$RUNNER_OS" = "Linux" ] && ! ldconfig -p | grep -q 'libGL\.so\.1'; then
  # the CAD kernel (OpenCascade) needs GL
  sudo apt-get -qq update
  sudo apt-get -qq install -y --no-install-recommends libgl1 libglu1-mesa >/dev/null
fi
python3 -m venv "$RUNNER_TEMP/fabrouter-venv"
"$RUNNER_TEMP/fabrouter-venv/bin/pip" install --quiet --disable-pip-version-check "$GITHUB_ACTION_PATH"
