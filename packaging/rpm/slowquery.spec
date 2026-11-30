# SlowQuery with its own Python virtualenv under /opt/slowquery.
# Built by tools/build_rpm.sh inside a disposable Amazon Linux 2023 container:
# %build creates the virtualenv at its final path, so nothing needs relocating.

%global debug_package %{nil}
# The bundled virtualenv is shipped as built (no stripping, shebang mangling
# or byte-compiling with the system interpreter).
%global __os_install_post %{nil}

Name:           slowquery
Version:        %{pkg_version}
Release:        1%{?dist}
Summary:        Web UI for slow query statistics (MySQL, MongoDB, PostgreSQL, SQL Server)
License:        Apache-2.0
URL:            https://github.com/bylee5/slowquery
Source0:        %{name}-%{version}.tar.gz
BuildArch:      x86_64
# The virtualenv brings its own libraries; only the interpreter comes from the OS.
AutoReqProv:    no
Requires:       python3 >= 3.9
Requires(pre):  shadow-utils
BuildRequires:  python3
BuildRequires:  python3-pip
BuildRequires:  systemd-rpm-macros

%description
SlowQuery shows query digests stored by pt-query-digest (MySQL) and by its own
collectors (MongoDB, PostgreSQL, SQL Server) as searchable tables and graphs,
and lets you review queries. A Python port of Box Anemometer.

%prep
%autosetup -n %{name}-%{version}

%build
rm -rf /opt/slowquery
python3 -m venv /opt/slowquery/venv
/opt/slowquery/venv/bin/pip install --no-cache-dir --upgrade pip
/opt/slowquery/venv/bin/pip install --no-cache-dir ".[mongodb,postgresql,mssql]" gunicorn tzdata

%install
mkdir -p %{buildroot}/opt/slowquery/static
cp -a /opt/slowquery/venv %{buildroot}/opt/slowquery/
cp -a js css img %{buildroot}/opt/slowquery/static/
install -m 0644 conf/config.sample.py %{buildroot}/opt/slowquery/config.sample.py
install -D -m 0640 conf/config.sample.py %{buildroot}%{_sysconfdir}/slowquery/config.py
install -D -m 0640 packaging/rpm/slowquery.sysconfig %{buildroot}%{_sysconfdir}/sysconfig/slowquery
install -D -m 0644 packaging/rpm/slowquery.service %{buildroot}%{_unitdir}/slowquery.service
install -D -m 0644 packaging/rpm/slowquery-collect.service %{buildroot}%{_unitdir}/slowquery-collect.service
install -D -m 0644 packaging/rpm/slowquery-collect.timer %{buildroot}%{_unitdir}/slowquery-collect.timer
mkdir -p %{buildroot}%{_bindir}
ln -s /opt/slowquery/venv/bin/slowquery-collect %{buildroot}%{_bindir}/slowquery-collect

%pre
getent group slowquery >/dev/null || groupadd -r slowquery
getent passwd slowquery >/dev/null || \
    useradd -r -g slowquery -d /opt/slowquery -s /sbin/nologin -c "SlowQuery" slowquery
exit 0

%post
# A fixed session key, so all gunicorn workers (and restarts) accept the same cookie.
if grep -q '^SLOWQUERY_SECRET_KEY=$' %{_sysconfdir}/sysconfig/slowquery; then
    key=$(od -An -N32 -tx1 /dev/urandom | tr -d ' \n')
    sed -i "s/^SLOWQUERY_SECRET_KEY=$/SLOWQUERY_SECRET_KEY=$key/" %{_sysconfdir}/sysconfig/slowquery
fi
%systemd_post slowquery.service slowquery-collect.timer

%preun
%systemd_preun slowquery.service slowquery-collect.timer

%postun
%systemd_postun_with_restart slowquery.service

%files
%license LICENSE
%doc README.md
/opt/slowquery
%{_bindir}/slowquery-collect
%dir %attr(0750,root,slowquery) %{_sysconfdir}/slowquery
%config(noreplace) %attr(0640,root,slowquery) %{_sysconfdir}/slowquery/config.py
%config(noreplace) %attr(0640,root,slowquery) %{_sysconfdir}/sysconfig/slowquery
%{_unitdir}/slowquery.service
%{_unitdir}/slowquery-collect.service
%{_unitdir}/slowquery-collect.timer
