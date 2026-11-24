from nexus.graph.legibility import Legibility, legibility


def test_legibility_counts() -> None:
    text = (
        "-- c\nWITH RECURSIVE x AS (\n  SELECT 1\n)\n"
        "SELECT * FROM a JOIN b ON LOCATE(',', a.p) = 0\n"
    )
    assert legibility(text) == Legibility(lines=4, joins=1, recursive=True, manual_path_state=True)


def test_legibility_gql_pattern_edges() -> None:
    text = "MATCH (a)-[t:TransfersTo]->(b)-[o:Owns]->(c)\n# comentário\nRETURN a\n"
    result = legibility(text)
    assert result == Legibility(lines=2, joins=2, recursive=False, manual_path_state=False)


def test_legibility_ignores_blank_lines() -> None:
    assert legibility("\n\n   \n").lines == 0
