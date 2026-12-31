# -*- coding: utf-8 -*-

# pyswip -- Python SWI-Prolog bridge
# Copyright (c) 2007-2012 Yüce Tekol
#
# Permission is hereby granted, free of charge, to any person obtaining a copy
# of this software and associated documentation files (the "Software"), to deal
# in the Software without restriction, including without limitation the rights
# to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
# copies of the Software, and to permit persons to whom the Software is
# furnished to do so, subject to the following conditions:
#
# The above copyright notice and this permission notice shall be included in all
# copies or substantial portions of the Software.
#
# THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
# IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
# FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
# AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
# LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
# OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
# SOFTWARE.


"""
Tests the Prolog class.
"""

import os.path
import subprocess
import sys
import unittest
from concurrent.futures import ThreadPoolExecutor

import pytest

from pyswip import Atom, Variable
from pyswip.core import PL_PRUNED, PL_foreign_control, PL_retry
from pyswip.prolog import Prolog, NestedQueryError, PrologError, format_prolog


class TestProlog(unittest.TestCase):
    """
    Unit tests for prolog module (contains only Prolog class).
    """

    def test_nested_queries(self):
        """
        SWI-Prolog cannot have nested queries called by the foreign function
        interface, that is, if we open a query and are getting results from it,
        we cannot open another query before closing that one.

        Since this is a user error, we just ensure that a appropriate error
        message is thrown.
        """

        # Add something to the base
        Prolog.assertz("father(john,mich)")
        Prolog.assertz("father(john,gina)")
        Prolog.assertz("mother(jane,mich)")

        somequery = "father(john, Y)"
        otherquery = "mother(jane, X)"

        # This should not throw an exception
        for _ in Prolog.query(somequery):
            pass
        for _ in Prolog.query(otherquery):
            pass

        with self.assertRaises(NestedQueryError):
            for q in Prolog.query(somequery):
                for j in Prolog.query(otherquery):
                    # This should throw an error, because I opened the second
                    # query
                    pass

    def test_prolog_functor_in_list(self):
        Prolog.assertz("f([g(a,b),h(a,b,c)])")
        self.assertEqual([{"L": ["g(a, b)", "h(a, b, c)"]}], list(Prolog.query("f(L)")))
        Prolog.retract("f([g(a,b),h(a,b,c)])")

    def test_prolog_functor_in_functor(self):
        Prolog.assertz("f([g([h(a,1), h(b,1)])])")
        self.assertEqual(
            [{"G": ["g(['h(a, 1)', 'h(b, 1)'])"]}], list(Prolog.query("f(G)"))
        )
        Prolog.assertz("a([b(c(x), d([y, z, w]))])")
        self.assertEqual(
            [{"B": ["b(c(x), d(['y', 'z', 'w']))"]}], list(Prolog.query("a(B)"))
        )
        Prolog.retract("f([g([h(a,1), h(b,1)])])")
        Prolog.retract("a([b(c(x), d([y, z, w]))])")

    def test_prolog_strings(self):
        """
        See: https://github.com/yuce/pyswip/issues/9
        """
        Prolog.assertz('some_string_fact("abc")')
        self.assertEqual([{"S": b"abc"}], list(Prolog.query("some_string_fact(S)")))

    def test_quoted_strings(self):
        """
        See: https://github.com/yuce/pyswip/issues/90
        """
        self.assertEqual([{"X": b"a"}], list(Prolog.query('X = "a"')))
        Prolog.assertz('test_quoted_strings("hello","world")')
        self.assertEqual(
            [{"A": b"hello", "B": b"world"}],
            list(Prolog.query("test_quoted_strings(A,B)")),
        )

    def test_prolog_read_file(self):
        """
        See: https://github.com/yuce/pyswip/issues/10
        """
        current_dir = os.path.dirname(os.path.abspath(__file__))
        path = os.path.join(current_dir, "test_read.pl")
        Prolog.consult("test_read.pl", relative_to=__file__)
        list(Prolog.query(f'read_file("{path}", S)'))

    def test_retract(self):
        Prolog.dynamic("person/1")
        Prolog.asserta("person(jane)")
        result = list(Prolog.query("person(X)"))
        self.assertEqual([{"X": "jane"}], result)
        Prolog.retract("person(jane)")
        result = list(Prolog.query("person(X)"))
        self.assertEqual([], result)

    def test_placeholder_2(self):
        joe = Atom("joe")
        ids = [1, 2, 3]
        Prolog.assertz("user(%p,%p)", joe, ids)
        result = list(Prolog.query("user(%p,IDs)", joe))
        self.assertEqual([{"IDs": [1, 2, 3]}], result)


format_prolog_fixture = [
    ("", (), ""),
    ("no-args", (), "no-args"),
    ("before%pafter", ("text",), 'before"text"after'),
    ("before%pafter", (123,), "before123after"),
    ("before%pafter", (123.45,), "before123.45after"),
    ("before%pafter", (Atom("foo"),), "before'foo'after"),
    ("before%pafter", (Variable(name="Foo"),), "beforeFooafter"),
    ("before%pafter", (False,), "before0after"),
    ("before%pafter", (True,), "before1after"),
    (
        "before%pafter",
        (["foo", 38, 45.897, [1, 2, 3]],),
        'before["foo",38,45.897,[1,2,3]]after',
    ),
]


@pytest.mark.parametrize("format, args, target", format_prolog_fixture)
def test_convert_to_prolog(format, args, target):
    assert format_prolog(format, args) == target


def test_atoms_are_released():
    def atom_count():
        query = "garbage_collect_atoms, statistics(atoms, N)"
        return list(Prolog.query(query))[0]["N"]

    before = atom_count()
    for i in range(1000):
        list(Prolog.query(f"X = atom_release_test_{i}"))
    assert atom_count() - before < 100


@pytest.mark.parametrize(
    "text", ['say "hi"', "it's", "C:\\new", "a\nb", 'a", Y = "injected', "\\"]
)
def test_placeholder_escapes_text(text):
    assert list(Prolog.query("X = %p", text)) == [{"X": text.encode()}]
    assert list(Prolog.query("X = %p", Atom(text))) == [{"X": text}]


def test_consult_path_with_quote(tmp_path):
    path = tmp_path / "it's.pl"
    path.write_text("consult_quote_test(1).")
    Prolog.consult(path)
    assert list(Prolog.query("consult_quote_test(X)")) == [{"X": 1}]


def test_nested_query_is_found_at_start():
    first = Prolog.query("member(X, [1, 2])")
    second = Prolog.query("member(X, [3, 4])")
    assert next(first) == {"X": 1}
    with pytest.raises(NestedQueryError):
        next(second)
    assert list(first) == [{"X": 2}]


def test_queries_in_threads():
    def run(i):
        return [r["X"] for r in Prolog.query("between(1, 50, X), Y = %p", i)]

    with ThreadPoolExecutor(8) as pool:
        for result in pool.map(run, range(400)):
            assert result == list(range(1, 51))


def test_retract_without_match():
    Prolog.dynamic("retract_test/1")
    with pytest.raises(PrologError):
        Prolog.retract("retract_test(1)")


def test_syntax_error_does_not_open_debugger():
    code = """
from pyswip.prolog import Prolog, PrologError
for _ in range(2):  # the debugger opened on the query after an uncaught error
    try:
        Prolog.assertz("foo((")
    except PrologError:
        print("caught")
"""
    result = subprocess.run(
        [sys.executable, "-c", code],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        timeout=60,
    )
    assert result.returncode == 0
    assert result.stdout.count(b"caught") == 2


def test_exception_in_foreign_predicate():
    def python_error_test(_):
        raise ValueError("wrong value")

    Prolog.register_foreign(python_error_test)
    with pytest.raises(PrologError, match="python_error.ValueError, wrong value"):
        list(Prolog.query("python_error_test(1)"))
    query = "catch(python_error_test(1), error(python_error(T, _), _), true)"
    assert list(Prolog.query(query))[0]["T"] == "ValueError"


def test_thread_releases_engine():
    def thread_count():
        query = "findall(T, thread_property(T, status(_)), L), length(L, N)"
        return list(Prolog.query(query))[0]["N"]

    before = thread_count()
    for _ in range(10):
        with ThreadPoolExecutor(1) as pool:
            pool.submit(lambda: list(Prolog.query("true"))).result()
    assert thread_count() <= before + 1  # Prolog can start its own gc thread


def test_consult_reports_errors_in_file(tmp_path):
    path = tmp_path / "bad.pl"
    path.write_text("consult_bad(1.\nconsult_good(2).\nconsult_bad(3.\n")
    with pytest.raises(PrologError, match="syntax_error.*syntax_error"):
        Prolog.consult(path)
    assert list(Prolog.query("consult_good(X)")) == [{"X": 2}]

    path.write_text("consult_good(3).\n")
    Prolog.consult(path)
    assert list(Prolog.query("consult_good(X)")) == [{"X": 3}]


def test_consult_ignores_warnings(tmp_path):
    path = tmp_path / "warning.pl"
    path.write_text("consult_warning(Singleton).\n")
    Prolog.consult(path)


def test_consult_missing_file():
    with pytest.raises(PrologError, match="existence_error"):
        Prolog.consult("no_such_file.pl", catcherrors=True)


THREAD_CODE = {
    "query is open when the thread ends": """
local = threading.local()
def run():
    local.query = Prolog.query("member(X, [1, 2])")
    next(local.query)
thread = threading.Thread(target=run)
thread.start()
thread.join()
""",
    "another thread closes the query": """
query = Prolog.query("member(X, [1, 2])")
next(query)
thread = threading.Thread(target=query.close)
thread.start()
thread.join()
""",
}


@pytest.mark.parametrize("name", THREAD_CODE)
def test_open_query_does_not_crash(name):
    code = "import threading\nfrom pyswip import Prolog\n" + THREAD_CODE[name]
    subprocess.run([sys.executable, "-c", code], check=True, timeout=60)


def test_exception_in_cleanup_of_foreign_predicate():
    def cleanup_error_test(value, control):
        if PL_foreign_control(control) == PL_PRUNED:
            raise ValueError("cleanup")
        value.unify(1)
        return PL_retry(1)

    Prolog.register_foreign(cleanup_error_test, nondeterministic=True)
    assert list(Prolog.query("once(cleanup_error_test(X))")) == [{"X": 1}]


def test_consult_reports_error_with_equation(tmp_path):
    path = tmp_path / "equation.pl"
    path.write_text(":- atom_length(1 = 2, x).\n")
    with pytest.raises(PrologError, match="Errors in .*type_error"):
        Prolog.consult(path)


@pytest.mark.parametrize("interrupt", [KeyboardInterrupt, SystemExit])
@pytest.mark.parametrize(
    "query", ["interrupt_test(1)", "catch(interrupt_test(1), _, true)"]
)
def test_interrupt_in_foreign_predicate(interrupt, query):
    def interrupt_test(_):
        raise interrupt

    Prolog.register_foreign(interrupt_test)
    with pytest.raises(interrupt):
        list(Prolog.query(query))
    assert list(Prolog.query("X = 1")) == [{"X": 1}]


def test_interrupt_in_cleanup_of_foreign_predicate():
    def interrupt_cleanup_test(value, control):
        if PL_foreign_control(control) == PL_PRUNED:
            raise KeyboardInterrupt
        value.unify(1)
        return PL_retry(1)

    Prolog.register_foreign(interrupt_cleanup_test, nondeterministic=True)
    with pytest.raises(KeyboardInterrupt):
        list(Prolog.query("interrupt_cleanup_test(X)", maxresult=1))
    assert list(Prolog.query("X = 1")) == [{"X": 1}]


def test_wrong_return_type_of_foreign_predicate():
    Prolog.register_foreign(lambda _: "text", name="return_type_test")
    with pytest.raises(PrologError, match="python_error.TypeError"):
        list(Prolog.query("return_type_test(1)"))


def test_exception_without_readable_text():
    class UnreadableError(Exception):
        def __str__(self):
            raise ValueError

    def unreadable_test(_):
        raise UnreadableError

    Prolog.register_foreign(unreadable_test)
    with pytest.raises(PrologError, match="python_error.UnreadableError"):
        list(Prolog.query("unreadable_test(1)"))
