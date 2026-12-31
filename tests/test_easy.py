"""Tests the conversion of values and the pythonic interface."""

from fractions import Fraction

import pytest

from pyswip import Functor, Prolog, Variable, call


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


def test_blob():
    assert "stream" in list(Prolog.query("current_output(X)"))[0]["X"]
