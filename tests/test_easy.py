"""Tests the conversion of values and the pythonic interface."""

import copy
import pickle
import subprocess
import sys
from fractions import Fraction

import pytest

from pyswip import Atom, Functor, Prolog, Query, Variable, call, getBool, newModule
from pyswip.core import PL_chars_to_term, PL_get_list, PL_get_nil, PL_new_term_refs


INTEGERS = [0, -1, 2**31, 2**40, -(2**63), 2**63 - 1, 2**63, 2**70, -(2**70)]


@pytest.mark.parametrize("number", INTEGERS)
def test_integers_keep_their_value(number):
    variable = Variable()
    variable.unify(number)
    assert variable.value == number
    assert Functor.fromTerm(Functor("f", 1)(number)).args == [number]
    assert list(Prolog.query("X = %p", number)) == [{"X": number}]


def test_non_ascii_text_keeps_its_value():
    text = "é¬日😀"
    variable = Variable()
    variable.unify(text)
    assert variable.value.decode() == text
    term = Functor.fromTerm(Functor(text, 1)(text))
    assert term.name.value == text
    assert term.args[0].value == text
    call(Functor("assertz", 1)(Functor(text, 1)(1)))
    assert list(Prolog.query(f"'{text}'(X)")) == [{"X": 1}]


def test_rational():
    assert list(Prolog.query("X is 1r3")) == [{"X": Fraction(1, 3)}]
    assert list(Prolog.query("X is -7r2")) == [{"X": Fraction(-7, 2)}]


@pytest.mark.parametrize("number", [Fraction(1, 3), Fraction(-7, 2), Fraction(2)])
def test_fraction_to_prolog(number):
    assert list(Prolog.query("X = %p, rational(X)", number)) == [{"X": number}]
    assert Functor.fromTerm(Functor("f", 1)(number)).args == [number]
    variable = Variable()
    variable.unify(number)
    assert variable.value == number


def test_blob():
    assert "stream" in list(Prolog.query("current_output(X)"))[0]["X"]


def test_functor_equality():
    assert Functor("foo", 1) == Functor("foo", 1)
    assert Functor("foo", 1) != Functor("foo", 2)
    foo = Functor("foo", 1)
    assert Functor.fromTerm(foo(1)) == Functor.fromTerm(foo(1))
    assert Functor.fromTerm(foo(1)) != Functor.fromTerm(foo(2))


def test_unified():
    variable = Variable()
    assert not variable.unified()
    variable.unify(3)
    assert variable.unified()


@pytest.mark.parametrize("value", [True, False])
def test_get_bool(value):
    variable = Variable()
    variable.unify(value)
    assert getBool(variable.handle) is value


def test_float_argument():
    assert Functor.fromTerm(Functor("f", 1)(1.5)).args == [1.5]


def test_inner_query_keeps_outer_query():
    number = Functor("query_test_number", 1)
    for i in (1, 2):
        call(Functor("assertz", 1)(number(i)))
    x, y = Variable(), Variable()
    outer = Query(number(x))
    assert outer.nextSolution()
    # While a query is open, the default module is "system".
    inner = Query(number(y), module=newModule("user"))
    assert inner.nextSolution()
    inner.closeQuery()
    assert outer.nextSolution()
    assert x.value == 2
    outer.closeQuery()


def test_false_from_c_is_false():
    args = PL_new_term_refs(2)
    PL_chars_to_term("[a|b]", args)
    assert PL_get_list(args, args + 1, args)
    assert not PL_get_nil(args)


def test_partial_list_keeps_its_tail():
    assert list(Prolog.query("X = [a, f(b)|c]")) == [{"X": "[a, f(b)|c]"}]
    assert list(Prolog.query("X = [a|T]"))[0]["X"].startswith("[a|_")
    assert list(Prolog.query("X = [a|T], T = [b]"))[0]["X"] == ["a", "b"]


def test_partial_list_in_foreign_predicate():
    received = []

    def partial_list_test(value):
        received.append((value.items, value.tail))

    Prolog.register_foreign(partial_list_test)
    assert list(Prolog.query("partial_list_test([1, 2|3])"))
    assert received == [([1, 2], 3)]


def test_atom_that_lives_until_exit():
    code = "import sys, pyswip; sys.modules['kept_atom'] = pyswip.Atom('kept')"
    subprocess.run([sys.executable, "-c", code], check=True, timeout=60)


def test_copies_of_an_atom():
    atom = Atom("atom_copy_test")
    assert copy.copy(atom) is atom
    assert copy.deepcopy([atom])[0] is atom
    assert pickle.loads(pickle.dumps(atom)) == atom


@pytest.mark.parametrize(
    "number",
    [10**5000, -(7**9000), Fraction(10**5000, 3)],
    ids=["positive", "negative", "fraction"],  # pytest cannot print the numbers
)
def test_long_numbers(number):
    assert list(Prolog.query("X = %p", number)) == [{"X": number}]
    assert Functor.fromTerm(Functor("f", 1)(number)).args == [number]
    variable = Variable()
    variable.unify(number)
    assert variable.value == number


def test_long_integer_in_compound_term():
    text = "1" + 5000 * "0"
    assert list(Prolog.query("Y is 10**5000, X = f(Y)"))[0]["X"] == f"f({text})"
    result = list(Prolog.query("Y is 10**5000, X = [Y|a]"))[0]["X"]
    assert result == f"[{text}|a]"
