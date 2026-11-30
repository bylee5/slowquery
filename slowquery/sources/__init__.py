"""Source server implementations of :class:`slowquery.explain.SourceExplainer`.

One module per DBMS (``mysql``, ``mongodb``, ...); each registers its class
with :func:`slowquery.explain.register`.
"""
