#!/usr/bin/env bash
# Build the RPM (Amazon Linux 2023, x86_64) in Docker.
#
#   tools/build_rpm.sh        # -> dist/slowquery-<version>-1.amzn2023.x86_64.rpm
#
# Packages the committed HEAD (git archive), not uncommitted changes.
set -euo pipefail

root="$(cd "$(dirname "$0")/.." && pwd)"
host_root="$(cd "$root" && (pwd -W 2>/dev/null || pwd))"  # Docker on Windows wants D:/...
image="${RPM_BUILD_IMAGE:-amazonlinux:2023}"
version="$(sed -n 's/^version = "\(.*\)"/\1/p' "$root/pyproject.toml")"

mkdir -p "$root/dist"
git -C "$root" archive --format=tar.gz --prefix="slowquery-$version/" \
    -o "$root/dist/slowquery-$version.tar.gz" HEAD
# MSYS_NO_PATHCONV: Git Bash on Windows would rewrite the container paths
MSYS_NO_PATHCONV=1 docker run --rm -v "$host_root/dist:/dist" "$image" bash -c \
    "dnf -y -q install tar gzip >/dev/null && tar -xzf /dist/slowquery-$version.tar.gz -O slowquery-$version/packaging/rpm/build-in-container.sh | bash -s $version"
ls -l "$root"/dist/slowquery-"$version"-*.rpm
