from importlib.metadata import version

import pipeline_common


def test_version_matches_installed_metadata() -> None:
    assert pipeline_common.__version__ == version("pipeline-common")
