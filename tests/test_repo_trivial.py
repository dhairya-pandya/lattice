from lattice.repo import is_trivial


def test_trivial_files():
    assert is_trivial("")
    assert is_trivial('"""Package."""\n')
    assert is_trivial("# just a comment\n")
    assert not is_trivial("from .a import b\n")
    assert not is_trivial("x = 1\n")
