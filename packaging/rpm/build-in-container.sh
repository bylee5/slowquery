#!/usr/bin/env bash
# Runs inside the build container (see tools/build_rpm.sh).
#   /dist   source tarball in, RPM out
set -euo pipefail
version="$1"

dnf -y -q install rpm-build systemd-rpm-macros python3 python3-pip tar gzip >/dev/null
mkdir -p ~/rpmbuild/SOURCES
cp "/dist/slowquery-$version.tar.gz" ~/rpmbuild/SOURCES/
tar -xzf "/dist/slowquery-$version.tar.gz" -O "slowquery-$version/packaging/rpm/slowquery.spec" \
    > ~/rpmbuild/slowquery.spec
rpmbuild -bb --define "pkg_version $version" ~/rpmbuild/slowquery.spec
cp ~/rpmbuild/RPMS/x86_64/slowquery-"$version"-*.rpm /dist/
