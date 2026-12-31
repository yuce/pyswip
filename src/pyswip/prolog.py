# Copyright (c) 2007-2024 Yüce Tekol and PySwip Contributors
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
Provides the basic Prolog interface.
"""

import inspect
import re
import threading
from fractions import Fraction
from typing import Union, Generator, Callable, Optional, Tuple
from pathlib import Path

from pyswip import core
from pyswip.utils import resolve_path
from pyswip.core import (
    SWI_HOME_DIR,
    PL_STRING,
    REP_UTF8,
    PL_Q_NODEBUG,
    PL_Q_CATCH_EXCEPTION,
    PL_Q_NORMAL,
    PL_FA_NONDETERMINISTIC,
    PL_initialise,
    PL_open_foreign_frame,
    PL_new_term_ref,
    PL_chars_to_term,
    PL_call,
    PL_discard_foreign_frame,
    PL_new_term_refs,
    PL_put_chars,
    PL_predicate,
    PL_open_query,
    PL_next_solution,
    PL_copy_term_ref,
    PL_exception,
    PL_cut_query,
    PL_thread_self,
    PL_thread_attach_engine,
    PL_thread_destroy_engine,
    PL_register_foreign_in_module,
)


__all__ = "PrologError", "NestedQueryError", "Prolog"


RE_PLACEHOLDER = re.compile(r"%p")
QUOTE_ATOM = "'"
QUOTE_STRING = '"'


INIT_GOALS = [
    """
    asserta(pyrun(GoalString,BindingList) :-
        (read_term_from_atom(GoalString, Goal, [variable_names(BindingList)]),
        call(Goal)))
    """,
    # consult/1 prints most errors in a file and then succeeds. The hook collects
    # them. The global variable is local to the thread that consults.
    """
    asserta((user:message_hook(Message, error, _) :-
        nb_current(pyswip_errors, Errors),
        Errors \\== off,
        nb_setval(pyswip_errors, [Message|Errors]),
        fail))
    """,
    """
    asserta((pyconsult(File, Errors) :-
        nb_setval(pyswip_errors, []),
        catch(consult(File), Error, (nb_setval(pyswip_errors, off), throw(Error))),
        nb_getval(pyswip_errors, Reversed),
        nb_setval(pyswip_errors, off),
        findall(Text, (member(Term, Reversed), term_to_atom(Term, Text)), Texts),
        reverse(Texts, Errors)))
    """,
    # An uncaught error must not open the interactive debugger of Prolog.
    "set_prolog_flag(debug_on_error, false)",
]


class PrologError(Exception):
    pass


class NestedQueryError(PrologError):
    """
    SWI-Prolog does not accept nested queries, that is, opening a query while the previous one was not closed.
    As this error may be somewhat difficult to debug in foreign code, it is automatically treated inside PySwip
    """

    pass


def __initialize():
    args = []
    args.append("./")
    args.append("-q")  # --quiet
    args.append("--nosignals")  # "Inhibit any signal handling by Prolog"
    if SWI_HOME_DIR:
        args.append(f"--home={SWI_HOME_DIR}")

    result = PL_initialise(len(args), args)
    # result is a boolean variable (i.e. 0 or 1) indicating whether the
    # initialisation was successful or not.
    if not result:
        raise PrologError(
            "Could not initialize the Prolog environment."
            "PL_initialise returned %d" % result
        )

    swipl_fid = PL_open_foreign_frame()
    swipl_load = PL_new_term_ref()
    for goal in INIT_GOALS:
        PL_chars_to_term(goal, swipl_load)
        PL_call(swipl_load, None)
    PL_discard_foreign_frame(swipl_fid)


__initialize()


# NOTE: These imports MUST come after _initialize is called!!
from pyswip.easy import (  # noqa: E402
    getTerm,
    Atom,
    Variable,
    _callbackWrapper,
    _foreignWrapper,
    _raiseInterrupt,
    _rationalText,
    _toText,
    cwraps,
)


class _ThreadEngine:
    """Releases the Prolog engine of a thread when the thread ends.

    Python drops the thread-local values of a thread in that same thread.
    """

    def __init__(self):
        self.thread_id = threading.get_ident()

    def __del__(self):
        if self.thread_id == threading.get_ident() and core._isCleaned is False:
            PL_thread_destroy_engine()


class Prolog:
    """Provides the entry point for the Prolog interface"""

    # We keep track of open queries to avoid nested queries.
    # Each thread has its own Prolog engine, so each thread has its own flag.
    _open_query = threading.local()
    _engine = threading.local()

    class _QueryWrapper(object):
        def __call__(self, query, maxresult, catcherrors, normalize):
            # This is a generator: the check runs when the query starts.
            if getattr(Prolog._open_query, "value", None):
                raise NestedQueryError("The last query was not closed")

            Prolog._init_prolog_thread()
            swipl_fid = PL_open_foreign_frame()

            swipl_args = PL_new_term_refs(2)
            swipl_goalCharList = swipl_args
            swipl_bindingList = swipl_args + 1

            PL_put_chars(
                swipl_goalCharList, PL_STRING | REP_UTF8, -1, query.encode("utf-8")
            )

            swipl_predicate = PL_predicate("pyrun", 2, None)

            plq = PL_Q_NODEBUG | PL_Q_CATCH_EXCEPTION if catcherrors else PL_Q_NORMAL
            swipl_qid = PL_open_query(None, plq, swipl_predicate, swipl_args)

            this_query = object()
            Prolog._open_query.value = this_query  # The query is now open
            try:
                while maxresult and PL_next_solution(swipl_qid):
                    _raiseInterrupt()
                    maxresult -= 1
                    swipl_list = PL_copy_term_ref(swipl_bindingList)
                    t = getTerm(swipl_list)
                    if normalize:
                        try:
                            v = t.value
                        except AttributeError:
                            v = {}
                            for r in [x.value for x in t]:
                                r = normalize_values(r)
                                v.update(r)
                        yield v
                    else:
                        yield t

                _raiseInterrupt()
                if PL_exception(swipl_qid):
                    term = getTerm(PL_exception(swipl_qid))

                    raise PrologError(
                        "".join(
                            [
                                "Caused by: '",
                                query,
                                "'. ",
                                "Returned: '",
                                str(term),
                                "'.",
                            ]
                        )
                    )

            finally:  # This ensures that, whatever happens, we close the query
                # Python can close the generator in another thread, or after the
                # engine is gone. Prolog crashes if we cut the query then.
                if (
                    core._isCleaned is False
                    and getattr(Prolog._open_query, "value", None) is this_query
                    and PL_thread_self() != -1
                ):
                    PL_cut_query(swipl_qid)
                    PL_discard_foreign_frame(swipl_fid)
                    Prolog._open_query.value = None
                    _raiseInterrupt()

    @classmethod
    def _init_prolog_thread(cls):
        pengine_id = PL_thread_self()
        if pengine_id == -1:
            pengine_id = PL_thread_attach_engine(None)
            if pengine_id > 0:
                cls._engine.value = _ThreadEngine()
        if pengine_id == -1:
            raise PrologError("Unable to attach new Prolog engine to the thread")
        elif pengine_id == -2:
            print("{WARN} Single-threaded swipl build, beware!")

    @classmethod
    def _run_once(cls, format: str, *args, catcherrors: bool) -> None:
        if next(cls.query(format, *args, catcherrors=catcherrors), None) is None:
            raise PrologError(f"The goal failed: {format}")

    @classmethod
    def asserta(cls, format: str, *args, catcherrors: bool = False) -> None:
        """
        Assert a clause (fact or rule) into the database.

        ``asserta`` asserts the clause as the first clause of the predicate.

        See `asserta/1 <https://www.swi-prolog.org/pldoc/doc_for?object=asserta/1>`_ in SWI-Prolog documentation.

        :param format:
            The format to be used to generate the clause.
            The placeholders (``%p``) are replaced by the ``args`` if one ore more arguments are given.
        :param args:
            Arguments to replace the placeholders in the ``format`` string
        :param catcherrors:
            Catches the exception raised during goal execution

        .. Note::
            Currently, If no arguments given, the format string is used as the raw clause, even if it contains a placeholder.
            This behavior is kept for for compatibility reasons.
            It may be removed in future versions.

        >>> Prolog.asserta("big(airplane)")
        >>> Prolog.asserta("small(mouse)")
        >>> Prolog.asserta('''bigger(A, B) :-
        ...    big(A),
        ...    small(B)''')
        >>> nums = list(range(5))
        >>> Prolog.asserta("numbers(%p)", nums)
        """
        cls._run_once(format.join(["asserta((", "))."]), *args, catcherrors=catcherrors)

    @classmethod
    def assertz(cls, format: str, *args, catcherrors: bool = False) -> None:
        """
        Assert a clause (fact or rule) into the database.

        ``assertz`` asserts the clause as the last clause of the predicate.

        See `assertz/1 <https://www.swi-prolog.org/pldoc/doc_for?object=assertz/1>`_ in SWI-Prolog documentation.

        :param format:
            The format to be used to generate the clause.
            The placeholders (``%p``) are replaced by the ``args`` if one ore more arguments are given.
        :param catcherrors:
            Catches the exception raised during goal execution

        .. Note::
            Currently, If no arguments given, the format string is used as the raw clause, even if it contains a placeholder.
            This behavior is kept for for compatibility reasons.
            It may be removed in future versions.

        >>> Prolog.assertz("big(airplane)")
        >>> Prolog.assertz("small(mouse)")
        >>> Prolog.assertz('''bigger(A, B) :-
        ...    big(A),
        ...    small(B)''')
        >>> nums = list(range(5))
        >>> Prolog.assertz("numbers(%p)", nums)
        """
        cls._run_once(format.join(["assertz((", "))."]), *args, catcherrors=catcherrors)

    @classmethod
    def dynamic(cls, *terms: str, catcherrors: bool = False) -> None:
        """Informs the interpreter that the definition of the predicate(s) may change during execution

        See `dynamic/1 <https://www.swi-prolog.org/pldoc/doc_for?object=dynamic/1>`_ in SWI-Prolog documentation.

        :param terms: One or more predicate indicators
        :param catcherrors: Catches the exception raised during goal execution

        :raises ValueError: if no terms was given.

        >>> Prolog.dynamic("person/1")
        >>> Prolog.asserta("person(jane)")
        >>> list(Prolog.query("person(X)"))
        [{'X': 'jane'}]
        >>> Prolog.retractall("person(_)")
        >>> list(Prolog.query("person(X)"))
        []
        """
        if len(terms) < 1:
            raise ValueError("One or more terms must be given")
        params = ",".join(terms)
        cls._run_once(f"dynamic(({params}))", catcherrors=catcherrors)

    @classmethod
    def retract(cls, format: str, *args, catcherrors: bool = False) -> None:
        """
        Removes the fact or clause from the database

        See `retract/1 <https://www.swi-prolog.org/pldoc/doc_for?object=retract/1>`_ in SWI-Prolog documentation.

        :raises PrologError: if no clause matches

        :param format:
            The format to be used to generate the term.
            The placeholders (``%p``) are replaced by the ``args`` if one ore more arguments are given.
        :param catcherrors:
            Catches the exception raised during goal execution

        .. Note::
            Currently, If no arguments given, the format string is used as the raw term, even if it contains a placeholder.
            This behavior is kept for for compatibility reasons.
            It may be removed in future versions.


        >>> Prolog.dynamic("person/1")
        >>> Prolog.asserta("person(jane)")
        >>> list(Prolog.query("person(X)"))
        [{'X': 'jane'}]
        >>> Prolog.retract("person(jane)")
        >>> list(Prolog.query("person(X)"))
        []
        >>> Prolog.dynamic("numbers/1")
        >>> nums = list(range(5))
        >>> Prolog.asserta("numbers(10)")
        >>> Prolog.asserta("numbers(%p)", nums)
        >>> list(Prolog.query("numbers(X)"))
        [{'X': [0, 1, 2, 3, 4]}, {'X': 10}]
        >>> Prolog.retract("numbers(%p)", nums)
        >>> list(Prolog.query("numbers(X)"))
        [{'X': 10}]
        """
        cls._run_once(format.join(["retract((", "))."]), *args, catcherrors=catcherrors)

    @classmethod
    def retractall(cls, format: str, *args, catcherrors: bool = False) -> None:
        """
        Removes all facts or clauses in the database where the ``head`` unifies.

        See `retractall/1 <https://www.swi-prolog.org/pldoc/doc_for?object=retractall/1>`_ in SWI-Prolog documentation.

        :param format: The term to unify with the facts or clauses in the database
        :param catcherrors: Catches the exception raised during goal execution

        >>> Prolog.dynamic("person/1")
        >>> Prolog.asserta("person(jane)")
        >>> Prolog.asserta("person(joe)")
        >>> list(Prolog.query("person(X)"))
        [{'X': 'joe'}, {'X': 'jane'}]
        >>> Prolog.retractall("person(_)")
        >>> list(Prolog.query("person(X)"))
        []
        """
        cls._run_once(
            format.join(["retractall((", "))."]), *args, catcherrors=catcherrors
        )

    @classmethod
    def consult(
        cls,
        path: Union[str, Path],
        *,
        catcherrors: bool = False,
        relative_to: Union[str, Path] = "",
    ) -> None:
        """
        Reads the given Prolog source file

        The file is always reloaded when called.

        If the file has errors, for example a syntax error, Prolog skips the wrong clauses and loads the rest.
        Then this method raises ``PrologError`` with all the errors.
        Each message of kind ``error`` that Prolog prints during the load counts as an error.

        See `consult/1 <https://www.swi-prolog.org/pldoc/doc_for?object=consult/1>`_ in SWI-Prolog documentation.

        Tilde character (``~``) in paths are expanded to the user home directory

        >>> Prolog.consult("~/my_files/hanoi.pl")
        >>> # consults file /home/me/my_files/hanoi.pl

        ``relative_to`` keyword argument makes it easier to construct the consult path.
        This keyword is no-op, if the consult path is absolute.
        If the given ``relative_to`` path is a file, then the consult path is updated to become a sibling of that path.

        Assume you have the ``/home/me/project/facts.pl`` that you want to consult from the ``run.py`` file which exists in the same directory ``/home/me/project``.
        Using the built-in ``__file__`` constant which contains the path of the current Python file , it becomes very easy to do that:

        >>> Prolog.consult("facts.pl", relative_to=__file__)

        If the given `relative_path` is a directory, then the consult path is updated to become a child of that path.

        >>> project_dir = "~/projects"
        >>> Prolog.consult("facts1.pl", relative_to=project_dir)

        :param path: The path to the Prolog source file
        :param catcherrors: Catches the exception raised during goal execution
        :param relative_to: The path where the consulted file is relative to
        """
        path = resolve_path(path, relative_to)
        goal = f"pyconsult({quote_prolog(path.as_posix(), QUOTE_ATOM)}, Errors)"
        errors = next(cls.query(goal, catcherrors=catcherrors))["Errors"]
        if errors:
            raise PrologError(f"Errors in '{path}': {'; '.join(errors)}")

    @classmethod
    def query(
        cls,
        format: str,
        *args,
        maxresult: int = -1,
        catcherrors: bool = True,
        normalize: bool = True,
    ) -> Generator:
        """Run a prolog query and return a generator

        Use the generator only in the thread that starts it.

        If the query is a yes/no question, returns {} for yes, and nothing for no.
        Otherwise returns a generator of dicts with variables as keys.

        :param format:
            The format to be used to generate the query.
            The placeholders (``%p``) are replaced by the ``args`` if one ore more arguments are given.
        :param args:
            Arguments to replace the placeholders in the ``format`` string
        :param maxresult:
            Maximum number of results to return
        :param catcherrors:
            Catches the exception raised during goal execution
        :param normalize:
            Return normalized values

        .. Note::
            Currently, If no arguments given, the format string is used as the raw query, even if it contains a placeholder.
            This behavior is kept for for compatibility reasons.
            It may be removed in future versions.

        >>> Prolog.assertz("father(michael,john)")
        >>> Prolog.assertz("father(michael,gina)")
        >>> bool(list(Prolog.query("father(michael,john)")))
        True
        >>> bool(list(Prolog.query("father(michael,olivia)")))
        False
        >>> print(sorted(Prolog.query("father(michael,X)")))
        [{'X': 'gina'}, {'X': 'john'}]
        """
        if args:
            query = format_prolog(format, args)
        else:
            query = format
        return cls._QueryWrapper()(query, maxresult, catcherrors, normalize)

    @classmethod
    def register_foreign(
        cls,
        func: Callable,
        /,
        name: str = "",
        arity: Optional[int] = None,
        *,
        module: str = "",
        nondeterministic: bool = False,
    ):
        """
        Registers a Python callable as a Prolog predicate

        :param func:
            Callable to be registered. The callable should return a value in ``foreign_t``, ``True`` or ``False`` or ``None``.
            Returning ``None`` is equivalent to returning ``True``.
            An exception becomes the Prolog error ``error(python_error(Type, Message), _)``.
            ``KeyboardInterrupt`` and ``SystemExit`` stop the query, and the caller of the query gets them.
        :param name:
            Name of the callable. If the name is not specified, it is derived from ``func.__name__``.
        :param arity:
            Number of parameters of the callable. If not specified, it is derived from the callable signature.
        :param module:
            Name of the module to register the predicate. By default, the current module.
        :param nondeterministic:
            Set the foreign callable as nondeterministic
        """
        if not callable(func):
            raise ValueError("func is not callable")
        module = module or None
        flags = PL_FA_NONDETERMINISTIC if nondeterministic else 0
        if arity is None:
            arity = len(inspect.signature(func).parameters)
            if nondeterministic:
                arity -= 1
        if not name:
            name = func.__name__

        fwrap = _callbackWrapper(arity, nondeterministic)(
            _foreignWrapper(func, nondeterministic)
        )
        cwraps.append(fwrap)
        return PL_register_foreign_in_module(module, name, arity, fwrap, flags)


def normalize_values(values):
    from pyswip.easy import Atom, Functor, PartialList

    if isinstance(values, Atom):
        return values.value
    if isinstance(values, Functor):
        normalized = str(values.name.value)
        if values.arity:
            normalized_args = [_toText(normalize_values(arg)) for arg in values.args]
            normalized = normalized + "(" + ", ".join(normalized_args) + ")"
        return normalized
    elif isinstance(values, PartialList):
        return str(
            PartialList(normalize_values(values.items), normalize_values(values.tail))
        )
    elif isinstance(values, dict):
        return {key: normalize_values(v) for key, v in values.items()}
    elif isinstance(values, (list, tuple)):
        return [normalize_values(v) for v in values]
    return values


def quote_prolog(text: str, quote: str) -> str:
    text = text.replace("\\", "\\\\").replace(quote, "\\" + quote)
    return quote + text.replace("\n", "\\n") + quote


def make_prolog_str(value) -> str:
    if isinstance(value, str):
        return quote_prolog(value, QUOTE_STRING)
    elif isinstance(value, list):
        inner = ",".join(make_prolog_str(v) for v in value)
        return f"[{inner}]"
    elif isinstance(value, Atom):
        return quote_prolog(value.value, QUOTE_ATOM)
    elif isinstance(value, Variable):
        # TODO: escape variable name
        return value.chars
    elif isinstance(value, Fraction):
        return _rationalText(value)
    elif value is True:
        return "1"
    elif value is False:
        return "0"
    return _toText(value)


def format_prolog(fmt: str, args: Tuple) -> str:
    frags = RE_PLACEHOLDER.split(fmt)
    if len(args) != len(frags) - 1:
        raise ValueError("Number of arguments must match the number of placeholders")
    fs = []
    for i in range(len(args)):
        fs.append(frags[i])
        fs.append(make_prolog_str(args[i]))
    fs.append(frags[-1])
    return "".join(fs)
