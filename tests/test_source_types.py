from anemometer.source_types import digest_source_types, source_type_info


def test_source_types():
    assert source_type_info(None).name == "default"
    assert source_type_info("slow_query_log").digest_layout
    assert not source_type_info("performance_schema").digest_layout
    mongo = source_type_info("mongodb")
    assert (mongo.code_language, mongo.definitions_title) == ("js", "Indexes")
    assert source_type_info("something_new").digest_layout
    assert {"slow_query_log", "mongodb", "mssql", "postgresql"} <= set(digest_source_types())
