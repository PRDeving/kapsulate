"""Run all guest tests locally or a deterministic slice on each CI runner."""
import sys
import unittest


def cases(suite):
    for item in suite:
        if isinstance(item, unittest.TestSuite):
            yield from cases(item)
        else:
            yield item


def select(suite, shard):
    index, count = map(int, shard.split("/"))
    tests = sorted(cases(suite), key=lambda test: test.id())
    if not 1 <= index <= count <= len(tests):
        raise ValueError(f"Invalid shard {shard} for {len(tests)} tests")
    return unittest.TestSuite(tests[index - 1::count])


if __name__ == "__main__":
    loader = unittest.TestLoader()
    suite = loader.discover("tests/infrastructure")
    if loader.errors:
        sys.exit("\n".join(loader.errors))
    result = unittest.TextTestRunner(verbosity=2).run(select(suite, sys.argv[1]))
    sys.exit(not result.wasSuccessful())
