#!/bin/sh
# Shared release pin for the macOS installer and the native compatibility gate.
set -eu
if [ "$(uname -s)/$(uname -m)" != Darwin/arm64 ]; then
  printf '%s\n' 'The pinned CLI download is for Apple silicon. Set AGY_BIN to your macOS CLI.' >&2
  exit 1
fi
dest=${1:?usage: download-antigravity-cli-macos.sh DIRECTORY}
release=1.5.19-4821414830800896
url="https://storage.googleapis.com/antigravity-public/antigravity-cli/$release/darwin-arm/cli_mac_arm64.tar.gz"
archive_sha512=d798b1b2f91eb88a43c304ea5075db13cb069f01219c3b9f370037dc2c89d7e6c36ee96f160f9019947c1f5b55e744d8102e8303271d618f70d71cdb0911b213
binary_sha256=757cf6cc4e88ca128a797d8275991537af0cc7943fbefc1c207332d32aabf0f7
mkdir -p "$dest"
(
  cd "$dest"
  curl --proto '=https' --proto-redir '=https' --fail --location --silent --show-error --retry 3 \
    --output antigravity.tar.gz "$url"
  printf '%s  antigravity.tar.gz\n' "$archive_sha512" | shasum -a 512 --check --status
  tar -xOzf antigravity.tar.gz antigravity > antigravity.tmp
  printf '%s  antigravity.tmp\n' "$binary_sha256" | shasum -a 256 --check --status
  chmod 0755 antigravity.tmp
  mv -f antigravity.tmp antigravity
)
