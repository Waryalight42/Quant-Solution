from tempfile import TemporaryDirectory

from quant_solution.acquisition.demo import discover
from quant_solution.project import Project

with TemporaryDirectory() as root:
    result = discover(Project(root, create=True))
    assert result == discover(Project(root))
    print(result)
