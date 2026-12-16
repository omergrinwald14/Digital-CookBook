"""An import survives a busy main model: the lighter one takes the caption."""

import pytest
from google.genai import errors

from app import parser

SOUP = '{"title": "Soup", "ingredients": [], "steps": [], "tags": []}'


@pytest.mark.parametrize("code", [429, 503])      # out of quota, overloaded
def test_a_busy_main_model_hands_over_to_the_fallback_model(gemini_says, code):
    fake = gemini_says(SOUP, {parser.MODEL: code})
    assert parser.parse_recipe("soup caption", [])["title"] == "Soup"
    assert fake.calls == [parser.MODEL, parser.FALLBACK_MODEL]


def test_other_client_errors_are_not_retried(gemini_says):
    fake = gemini_says(SOUP, {parser.MODEL: 400})
    with pytest.raises(errors.ClientError):
        parser.parse_recipe("soup caption", [])
    assert fake.calls == [parser.MODEL]


def test_no_error_uses_main_model_only(gemini_says):
    fake = gemini_says(SOUP)
    parser.parse_recipe("soup caption", [])
    assert fake.calls == [parser.MODEL]
