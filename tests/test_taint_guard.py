"""Spec tests for llt.taint_guard (contracts.md, section taint_guard, R1 and R2).

The module under test is imported inside each test so collection succeeds
before the implementation card runs.
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pytest


def _scan(source):
    from llt.taint_guard import scan_nonpython_secret_returns

    return scan_nonpython_secret_returns(source)


def _stub(source):
    from llt.taint_guard import is_unimplemented_stub_source

    return is_unimplemented_stub_source(source)


# ---------------------------------------------------------------- R1 empty / comments

def test_scan_empty_string_returns_empty_list():
    assert _scan("") == []


def test_scan_none_returns_empty_list():
    assert _scan(None) == []


def test_scan_commented_return_and_plain_return_is_clean():
    assert _scan("// return password;\nreturn 42;") == []


def test_scan_commented_secret_return_alone_is_clean():
    assert _scan("// return password;") == []


def test_scan_trailing_comment_secret_is_ignored():
    assert _scan("return 1; // password") == []


# ---------------------------------------------------------------- R1 call shielding

def test_scan_constructor_call_shields_secret_arguments():
    src = 'return new NetworkCredential("CORP", user, password ?? string.Empty);'
    assert _scan(src) == []


def test_scan_plain_method_call_shields_secret_argument():
    assert _scan("return SignPayload(privateKey, body);") == []


def test_scan_parenthesized_call_still_shielded():
    assert _scan("return (SignPayload(privateKey, body));") == []


def test_scan_static_member_call_shields_secret():
    src = "return ProtectedData.Protect(Encoding.UTF8.GetBytes(secret), null, scope);"
    assert _scan(src) == []


def test_scan_generic_call_shields_secret():
    assert _scan("return GenericWrap<string>(api_key);") == []


def test_scan_indexer_call_shields_secret():
    assert _scan("return handlers[0](passphrase);") == []


def test_scan_target_typed_new_shields_secret():
    assert _scan("return new(password);") == []


# ---------------------------------------------------------------- R1 leaks

def test_scan_bare_secret_return_is_flagged():
    assert _scan("return password;") == [1]


def test_scan_string_concat_with_secret_is_flagged():
    assert _scan('return "Bearer " + api_key;') == [1]


def test_scan_secret_outside_nested_calls_is_flagged():
    assert _scan("return Outer(Inner(x), y) + password;") == [1]


def test_scan_grouping_parentheses_do_not_shield():
    assert _scan("return (password);") == [1]


def test_scan_member_access_on_secret_is_flagged():
    assert _scan("return private_key.Substring(0, 16);") == [1]


def test_scan_secret_inside_string_literal_is_masked():
    assert _scan('return "password";') == []


def test_scan_reports_one_based_line_numbers_for_each_leak():
    src = "int a = 1;\nreturn password;\nreturn 5;\nreturn secret;\n"
    assert _scan(src) == [2, 4]


@pytest.mark.parametrize(
    "ident",
    ["privateKey", "private_key", "private-key", "secret", "mnemonic",
     "seed_phrase", "seedphrase", "passphrase", "password", "api_key",
     "apiKey", "priv_key", "privkey", "SECRET", "Password"],
)
def test_scan_each_secret_identifier_form_is_flagged(ident):
    assert _scan("return %s;" % ident) == [1]


def test_scan_word_boundary_prevents_substring_match():
    assert _scan("return passwordless;") == []


# ---------------------------------------------------------------- R1 interpolation

def test_scan_csharp_interpolation_leak_is_flagged():
    assert _scan('return $"token={secret}";') == [1]


def test_scan_csharp_interpolation_with_shielded_call_is_clean():
    assert _scan('return $"hash={Hash(secret)}";') == []


def test_scan_csharp_verbatim_interpolation_leak_is_flagged():
    assert _scan('return $@"token={secret}";') == [1]


def test_scan_csharp_reverse_verbatim_interpolation_leak_is_flagged():
    assert _scan('return @$"token={secret}";') == [1]


def test_scan_js_template_interpolation_leak_is_flagged():
    assert _scan("return `key=${privateKey}`;") == [1]


def test_scan_js_template_interpolation_shielded_call_is_clean():
    assert _scan("return `hash=${sign(privateKey)}`;") == []


def test_scan_plain_string_with_braces_is_not_interpolated():
    assert _scan('return "token={secret}";') == []


# ---------------------------------------------------------------- R2 stub classifier

def test_stub_empty_source_is_false():
    assert _stub("") is False


def test_stub_none_source_is_false():
    assert _stub(None) is False


def test_stub_real_method_without_marker_is_false():
    assert _stub("public class A { public int F() { return 1; } }") is False


def test_stub_csharp_not_implemented_exception_is_true():
    src = "public class S { public bool F() => throw new NotImplementedException(); }"
    assert _stub(src) is True


def test_stub_python_not_implemented_error_is_true():
    assert _stub("def f(x):\n    raise NotImplementedError('todo')\n") is True


def test_stub_mixed_real_and_stub_methods_is_false():
    src = (
        "public class M { public int Done() { return 5; } "
        "public int Todo() { throw new NotImplementedException(); } }"
    )
    assert _stub(src) is False


def test_stub_void_return_with_commented_value_return_is_true():
    src = (
        "public class V { // return 5;\n"
        " public void Skip() { if (false) return; "
        "throw new NotImplementedException(); } }"
    )
    assert _stub(src) is True


def test_stub_marker_only_in_substring_word_is_false():
    assert _stub("class A { void F() { throw new MyNotImplementedExceptionX(); } }") is False


def test_stub_value_return_in_block_comment_is_ignored():
    src = "/* return 5; */ class A { void F() { throw new NotImplementedException(); } }"
    assert _stub(src) is True


def test_stub_value_return_in_python_comment_is_ignored():
    src = "# return 5\ndef f():\n    raise NotImplementedError\n"
    assert _stub(src) is True
