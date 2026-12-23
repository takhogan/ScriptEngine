# SPDX-License-Identifier: Apache-2.0
# Copyright (C) 2024-2026 ScriptEngine Contributors
"""image_matcher raises instead of exiting the process (A2): a detect called as
a library must not end its caller."""
import numpy as np
import pytest

from ScriptEngine.helpers.image_matcher import DetectorUnavailableError, ImageMatchError, ImageMatcher


def test_no_match_results_raise_instead_of_exiting():
    with pytest.raises(ImageMatchError):
        ImageMatcher.filter_matches({}, None, None, None, np.zeros((10, 10, 3), np.uint8), None)


def test_an_unknown_detector_is_an_image_match_error():
    assert issubclass(DetectorUnavailableError, ImageMatchError)
