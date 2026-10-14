def test_graph_roundtrip(graph):
    graph.query("CREATE (:A {x: $x})", {"x": 1})
    res = graph.query("MATCH (a:A) RETURN a.x")
    assert res.result_set == [[1]]
