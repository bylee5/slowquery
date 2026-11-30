"""Collect query statistics from MongoDB, MSSQL, PostgreSQL into the review tables.

MySQL is collected with pt-query-digest. For the other DBMSs a collector reads
the server's own statistics and writes them in pt-query-digest's table layout,
so the reports, graphs and reviews work unchanged. See
:mod:`slowquery.collectors.base` and the ``slowquery-collect`` command
(:mod:`slowquery.collectors.cli`).
"""
