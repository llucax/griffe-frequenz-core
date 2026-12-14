# License: MIT
# Copyright © 2026 Frequenz Energy-as-a-Service GmbH

# pylint: disable=too-many-lines

"""Document deprecations made with decorators and function calls.

This module recognizes the `@deprecated` decorator and the module attribute and
enum member helpers from
[`frequenz-core`](https://github.com/frequenz-floss/frequenz-core-python).
It documents all three the same way, following the
[deprecations guide](https://github.com/frequenz-floss/docs/blob/v0.x.x/python/deprecations.md).
You can use it instead of
[`griffe-warnings-deprecated`](https://mkdocstrings.github.io/griffe-warnings-deprecated/)
to document the decorator. See
[`DeprecationsExtension`][griffe_frequenz_core.deprecations.DeprecationsExtension]
for examples and how to enable the extension.
"""

from __future__ import annotations

import ast
import functools
import logging
import re
import weakref
from collections.abc import Callable, Iterable, Sequence
from typing import Any, NamedTuple

from griffe import (
    Attribute,
    Class,
    Decorator,
    Docstring,
    DocstringSection,
    DocstringSectionAdmonition,
    DocstringSectionKind,
    ExprCall,
    ExprKeyword,
    ExprName,
    ExprVarKeyword,
    ExprVarPositional,
    Extension,
    Extensions,
    Function,
    Module,
    Object,
    get_logger,
    safe_get_expression,
)

_logger = get_logger(__name__)

_NAMESPACE = "griffe_frequenz_core"
"""The key for the extension's data in an object's `extra` dictionary."""

_KIND = re.compile(r"\w[\w-]*")
"""The form of the admonition kinds the docstring parser produces, if lowercase.

The Google parser takes the word before the colon, lowercases it and replaces
spaces with dashes.
"""

_OVERLOAD_DECORATORS = frozenset({"typing.overload", "typing_extensions.overload"})
"""The overload decorators Griffe recognizes."""

_PART_NOTICES = {
    "an overload": "One of its overloads is deprecated.",
    "its setter": "Setting it is deprecated.",
    "its deleter": "Deleting it is deprecated.",
}
"""The generic notices for parts whose messages can't be read."""

_Notice = Callable[[list[DocstringSection]], None]
"""A callback that adds a deprecation notice to parsed docstring sections.

It can also only log a problem, without adding anything.
"""


class _DecoratorMessage(NamedTuple):
    """What the extension could read from a deprecation decorator."""

    message: str | None
    """The deprecation message, or `None` if it can't be read."""

    problem: str | None
    """Why the object needs a hand-written notice.

    It's `None` for an invalid call, since `invalid` covers that.
    """

    invalid: tuple[Any, ...] | None = None
    """The arguments of the warning about an invalid call, for `_warn()`.

    It's logged even if there is a hand-written notice.
    """


class _Part(NamedTuple):
    """A deprecated overload, property setter or deleter."""

    part: str
    """Which part is deprecated, as in "an overload"."""

    text: str
    """Its notice."""

    problem: str | None
    """Why it needs a hand-written notice."""


class _Parts:
    """The deprecated parts of a function or property, and their notice.

    Another extension can parse the docstring while Griffe is still visiting, so
    a part can come after the notice was placed. The notice is updated then.
    """

    def __init__(self, path: str, parts: list[_Part]) -> None:
        """Initialize the parts.

        Args:
            path: The path of the function or property, used in warnings.
            parts: The deprecated parts found so far.
        """
        self.path = path
        """The path of the function or property, used in warnings."""

        self.parts = parts
        """The deprecated parts found so far."""

        self.admonition: DocstringSectionAdmonition | None = None
        """The generated notice, once the docstring is parsed.

        It stays `None` if the docstring has a hand-written notice.
        """

    def text(self) -> str:
        """Return the text of the combined notice.

        Returns:
            The notices of all parts, without repeating any.
        """
        return "\n\n".join(dict.fromkeys(part.text for part in self.parts))


class _NoticedDocstring(Docstring):
    """A docstring that gets its deprecation notices when it is parsed.

    Wait until parsing to warn about any problem with a deprecation, too.
    mkdocstrings parses docstrings when rendering them, so this avoids warnings
    for objects that aren't documented.

    Griffe visits every module in a package. For a namespace package like
    `frequenz`, mkdocstrings also loads other installed packages using that
    namespace. Their missing notices shouldn't make this project's build fail.
    """

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        """Initialize the docstring.

        Args:
            *args: Positional arguments for [`Docstring`][griffe.Docstring].
            **kwargs: Keyword arguments for [`Docstring`][griffe.Docstring].
        """
        super().__init__(*args, **kwargs)
        self.notices: list[_Notice] = []
        """The callbacks that add notices, in the order they were added."""

    def parse(self, parser: Any = None, **options: Any) -> list[DocstringSection]:
        """Parse the docstring and add its deprecation notices.

        Args:
            parser: The docstring parser to use, as for
                [`Docstring.parse()`][griffe.Docstring.parse].
            **options: Additional docstring parsing options.

        Returns:
            The parsed docstring as a list of sections.
        """
        sections = super().parse(parser, **options)
        for notice in self.notices:
            notice(sections)
        return sections


def _check_text(option: str, value: Any, *, optional: bool = False) -> None:
    """Check that a text option is a string.

    YAML reads unquoted values like `123` or `yes` as numbers or booleans.
    Without this check, they could cause an unclear error while rendering.

    Args:
        option: The name of the option, used in the error.
        value: The value of the option.
        optional: Whether `None` is allowed.

    Raises:
        TypeError: If the value isn't a string, or `None` when that's allowed.
    """
    if isinstance(value, str) or (optional and value is None):
        return
    raise TypeError(
        f"The `{option}` option must be a string, not `{value}`. In "
        f'`mkdocs.yml`, put it in quotes, like `{option}: "{value}"`.'
    )


def _add_notice(obj: Object, notice: _Notice) -> None:
    """Add a deprecation notice when the object's docstring is parsed.

    Args:
        obj: The object whose docstring gets the notice.
        notice: The callback that adds the notice to the parsed sections.
    """
    docstring = obj.docstring
    if docstring is not None and "parsed" in vars(docstring):
        # Another extension already parsed it, so add the notice now.
        notice(docstring.parsed)
        return
    if not isinstance(docstring, _NoticedDocstring):
        docstring = (
            _NoticedDocstring("", parent=obj)
            if docstring is None
            else _NoticedDocstring(
                docstring.value,
                lineno=docstring.lineno,
                endlineno=docstring.endlineno,
                parent=docstring.parent,
                parser=docstring.parser,
                parser_options=docstring.parser_options,
            )
        )
        obj.docstring = docstring
    docstring.notices.append(notice)


def _literal(node: Any) -> Any:
    """Evaluate a Griffe expression as a Python literal.

    Args:
        node: The expression to evaluate.

    Returns:
        The literal value, or `None` if the expression is not a literal.
    """
    try:
        return ast.literal_eval(str(node))
    except (ValueError, SyntaxError, TypeError):
        return None


def _string(node: Any) -> str | None:
    """Evaluate a Griffe expression as a string literal.

    Args:
        node: The expression to evaluate.

    Returns:
        The string, or `None` if the expression isn't a string literal.
    """
    value = _literal(node)
    return value if isinstance(value, str) else None


class _AliasEntry(NamedTuple):
    """The information the extension could read from an alias entry."""

    name: str
    """The deprecated name, in the module where the alias is defined."""

    new: str | None
    """The fully qualified path of the target, or `None` if it can't be read."""

    local: bool
    """Whether the target is in the module where the alias is defined."""

    since: str | None
    """The version since which the alias is deprecated, or `None` if unknown."""

    since_given: bool
    """Whether `since` is passed, or could be passed in unpacked keyword arguments."""


class _SymbolEntry(NamedTuple):
    """The information the extension could read from a symbol entry."""

    name: str
    """The deprecated name, in the module where the symbol is defined."""

    value: Any
    """The expression passed as `value`, or `None` if it can't be read."""

    replacement: str | None
    """The fully qualified path of the replacement, or `None` if unknown."""

    replacement_given: bool
    """Whether `replacement` is passed, or could be passed in unpacked keyword arguments."""

    since: str | None
    """The version since which the symbol is deprecated, or `None` if unknown."""

    since_given: bool
    """Whether `since` is passed, or could be passed in unpacked keyword arguments."""

    message: str | None
    """The template of the runtime warning, or `None` if unknown."""

    message_given: bool
    """Whether `message` is passed, or could be passed in unpacked keyword arguments."""


def _link(new: str, *, local: bool) -> str:
    """Link a replacement in code font.

    Args:
        new: The fully qualified path of the replacement.
        local: Whether it's in the module of the documented object. In that
            case, its name alone is enough, like for a member of the same class.

    Returns:
        The Markdown cross-reference.
    """
    if local:
        return f"[`{new.rpartition('.')[2]}`][{new}]"
    return f"[`{new}`][]"


def _generic_message(*, since: str | None = None, new_link: str | None = None) -> str:
    """Build a notice with the information the extension has about a deprecation.

    The notice is shown in the documentation of the deprecated object, so it
    doesn't need to say which object is deprecated. If the extension doesn't know
    since which version the object is deprecated, or what to use instead, the
    notice leaves that out. If it knows neither, the notice only says that the
    object will be removed in a future release.

    Args:
        since: The version since which the object is deprecated, if known.
        new_link: The link to its replacement, if known.

    Returns:
        The notice.
    """
    if since is None and new_link is None:
        return "Deprecated. It will be removed in a future release."
    text = "Deprecated." if since is None else f"Deprecated since {since}."
    return text if new_link is None else f"{text} Use {new_link} instead."


def _alias_entry_arguments(
    call: ExprCall,
) -> tuple[Any, Any, Any, Any, Any] | None:
    """Get the arguments of an alias entry call.

    The arguments are matched the same way Python matches them for
    `DeprecatedAlias(name, /, *, new_module=None, new_name=None, since=None,
    message=None)`. At least one of `new_module` and `new_name` must be passed,
    while `since` and `message` are optional and independent. Passing `None` is
    the same as not passing the argument, like at runtime.

    The caller must check for unpacked arguments first, because this function
    would treat a `*args` or `**kwargs` as a normal argument.

    Args:
        call: The alias entry call to read.

    Returns:
        The expressions passed as the name, `new_module`, `new_name`, `since` and
            `message`, with `None` for the ones that weren't passed. If the call
            doesn't match the signature, `None`. This happens when an argument is
            missing, repeated, unknown or passed the wrong way, when neither
            `new_module` nor `new_name` is passed.
    """
    keywords = ("new_module", "new_name", "since", "message")
    name: Any = None
    bound: dict[str, Any] = {}
    for argument in call.arguments:
        if isinstance(argument, ExprKeyword):
            if argument.name not in keywords or argument.name in bound:
                return None
            if str(argument.value) != "None":
                bound[argument.name] = argument.value
        elif name is None:
            name = argument
        else:
            return None
    if name is None or not ("new_module" in bound or "new_name" in bound):
        return None
    return (
        name,
        bound.get("new_module"),
        bound.get("new_name"),
        bound.get("since"),
        bound.get("message"),
    )


def _symbol_entry_arguments(
    call: ExprCall,
) -> tuple[Any, Any, Any, Any, Any] | None:
    """Get the arguments of a symbol entry call.

    The arguments are matched the same way Python matches them for
    `DeprecatedSymbol(name, /, *, value, replacement=None, since=None,
    message=None)`. `value` is required, and it can be `None`, because that's a
    value too. For the other keywords, passing `None` is the same as not
    passing the argument, like at runtime.

    The caller must check for unpacked arguments first, because this function
    would treat a `*args` or `**kwargs` as a normal argument.

    Args:
        call: The symbol entry call to read.

    Returns:
        The expressions passed as the name, `value`, `replacement`, `since` and
            `message`, with `None` for the optional ones that weren't passed. If
            the call doesn't match the signature, `None`. This happens when an
            argument is missing, repeated, unknown or passed the wrong way.
    """
    keywords = ("value", "replacement", "since", "message")
    name: Any = None
    bound: dict[str, Any] = {}
    for argument in call.arguments:
        if isinstance(argument, ExprKeyword):
            if argument.name not in keywords or argument.name in bound:
                return None
            bound[argument.name] = argument.value
        elif name is None:
            name = argument
        else:
            return None
    if name is None or "value" not in bound:
        return None
    replacement, since, message = (
        None if str(bound.get(keyword)) == "None" else bound[keyword]
        for keyword in keywords[1:]
    )
    return name, bound["value"], replacement, since, message


def _symbol_warning(message: str, *, old: str, replacement: str | None) -> str | None:
    """Format the runtime warning of a symbol entry, like `frequenz-core` does.

    Args:
        message: The template passed as `message`.
        old: The fully qualified path of the symbol.
        replacement: The path passed as `replacement`, if there is one.

    Returns:
        The warning, or `None` if it's blank or the template can't be formatted.
            A template can only use `{old}`, and `{new}` if there is a
            replacement.
    """
    fields = {"old": old} if replacement is None else {"old": old, "new": replacement}
    try:
        warning = message.format(**fields)
    except (AttributeError, IndexError, KeyError, TypeError, ValueError):
        return None
    return warning if warning.strip() else None


class _WrapperArguments(NamedTuple):
    """The arguments of an enum wrapper call, with `None` for missing arguments."""

    value: Any
    """The value of the member."""

    message: Any
    """The runtime warning."""

    new_name: Any
    """The name of the member to use instead."""

    since: Any
    """The version the member is deprecated since."""


def _wrapper_arguments(call: ExprCall) -> _WrapperArguments | None:
    """Get the arguments of an enum wrapper call.

    Match arguments as Python does for `deprecated_member(value, message=None,
    *, new_name=None, since=None)`. The value and message can be positional or
    keyword arguments. `new_name` and `since` must be keyword arguments. At least
    one of `message` and `new_name` is required. Passing `None` for an optional
    argument is the same as not passing it, like at runtime.

    The caller must check for unpacked arguments first, because this function
    would treat `*args` or `**kwargs` as a normal argument.

    Args:
        call: The wrapper call to read.

    Returns:
        The argument expressions, or `None` if the call doesn't match the
            signature. This happens if an argument is missing, repeated, unknown
            or passed the wrong way, or if both `message` and `new_name` are
            missing.
    """
    parameters = ("value", "message", "new_name", "since")
    positions = iter(parameters[:2])
    bound: dict[str, Any] = {}
    for argument in call.arguments:
        name: str | None
        if isinstance(argument, ExprKeyword):
            name, node = argument.name, argument.value
        else:
            name, node = next(positions, None), argument
        if name is None or name not in parameters or name in bound:
            return None
        bound[name] = node
    if "value" not in bound:
        return None
    optional = {
        name: node
        for name, node in bound.items()
        if name != "value" and str(node) != "None"
    }
    if "message" not in optional and "new_name" not in optional:
        return None
    return _WrapperArguments(
        bound["value"],
        optional.get("message"),
        optional.get("new_name"),
        optional.get("since"),
    )


def _decorator_message(call: ExprCall) -> Any:
    """Find the message passed to a deprecation decorator call.

    Match arguments as Python does for `deprecated(message, /, *,
    category=DeprecationWarning, stacklevel=1)`. The message must be positional.
    The other arguments must be passed by keyword. `**kwargs` can't change the
    position of the message.

    The caller must check for `*args` first, because this function would treat
    it as a normal argument.

    Args:
        call: The decorator call to read.

    Returns:
        The message expression, or `None` if the arguments don't match the
            signature. This happens if the message is missing or passed by
            keyword, or if an argument is repeated or unknown.
    """
    keywords = ("category", "stacklevel")
    message: Any = None
    seen: set[str] = set()
    for argument in call.arguments:
        if isinstance(argument, ExprVarKeyword):
            continue
        if isinstance(argument, ExprKeyword):
            if argument.name not in keywords or argument.name in seen:
                return None
            seen.add(argument.name)
        elif message is None:
            message = argument
        else:
            return None
    return message


# Each option is a key in `mkdocs.yml`, so we can't group them.
class DeprecationsExtension(Extension):  # pylint: disable=too-many-instance-attributes
    """An extension to document deprecations made with decorators and helpers.

    The extension recognizes three ways to deprecate an object. For each object
    it finds, it:

    - Adds a `deprecated` label.
    - Stores the deprecation notice in the object's `deprecated` field.
    - Adds an admonition with the notice at the top of its docstring.

    The first is the `@deprecated` decorator, on a class, function, method or
    property:

    ```python
    from typing_extensions import deprecated

    @deprecated("mypkg.OldThing is deprecated. Use mypkg.NewThing instead.")
    class OldThing:
        '''A thing, now called `NewThing`.

        Deprecated:
            Deprecated since v1.2.0. Use [`NewThing`][mypkg.NewThing] instead.
        '''
    ```

    The decorator only takes a runtime warning. Write the documentation notice
    yourself, using a `Deprecated:` section in the docstring. Without one, the
    extension shows the decorator's message as the notice and logs a warning.

    mkdocstrings doesn't show the docstrings of overloads, property setters or
    deleters. Their notices go in the function or property's docstring instead.
    Only the deprecated parts get a label and field, not the whole object.
    A hand-written notice there stays where it was written. Without one, the
    extension combines the parts' messages into one notice and logs warnings.
    If the whole object is deprecated too, its own notice covers its parts.

    The second is a table of module aliases, used by a module's `__getattr__` to
    keep old names working:

    ```python
    from typing import TYPE_CHECKING, TypeAlias

    from frequenz.core.warnings import DeprecatedAlias, deprecated_symbols

    if TYPE_CHECKING:
        from mypkg.newmod import Widget as _Widget

        Widget: TypeAlias = _Widget  # plus its usual attribute docstring
    else:
        __getattr__ = deprecated_symbols(
            __name__,
            DeprecatedAlias("Widget", new_module="mypkg.newmod", since="v1.2.0"),
        )
    ```

    `deprecated_symbols()` is called `deprecated_aliases()` before
    `frequenz-core` 1.7.0. The extension reads both names the same way.

    The extension marks every alias in the table, even if it isn't declared for
    type checkers. Its notice is built from `default_message`, linking its
    target and saying since which version it is deprecated. `since` is optional,
    but without it the notice only says what to use instead, and the extension
    logs a warning.

    If an entry has `new_name`, the object was also renamed. If it doesn't have
    `new_module`, it points to another name in the same module. The entry's
    `message` is only used for the runtime warning, and doesn't change the
    notice. To change the notice, write it by hand.

    The same table can have `DeprecatedSymbol` entries too. Use one for a
    constant, type variable or type alias that is going away, not moving:

    ```python
    from datetime import timedelta
    from typing import TYPE_CHECKING, Final

    from frequenz.core.warnings import DeprecatedSymbol, deprecated_symbols

    TIMEOUT: Final = timedelta(seconds=30)

    _TIMEOUT_SECONDS: Final = 30.0

    if TYPE_CHECKING:
        TIMEOUT_SECONDS: Final = _TIMEOUT_SECONDS  # plus its attribute docstring
    else:
        __getattr__ = deprecated_symbols(
            __name__,
            DeprecatedSymbol(
                "TIMEOUT_SECONDS",
                value=_TIMEOUT_SECONDS,
                replacement="mypkg.TIMEOUT",
                since="v1.5.0",
            ),
        )
    ```

    The extension marks the symbol and shows the value it has, `30.0`, instead
    of the private name. If the entry's `value` isn't a private attribute of the
    module, it's shown as written in the entry.

    If you pass `replacement`, the extension builds the notice using
    `default_message`, just as it does for aliases. `replacement` is a fully
    qualified name. If it's in the same module, the link only shows its name.
    A `message` passed with `replacement` only changes the runtime warning.

    Without `replacement`, you should write a `Deprecated:` section in the
    symbol's docstring. Otherwise, the extension shows the runtime warning as
    the notice, after "Deprecated since <since>." if you pass `since`. If the
    entry has no `message` either, the notice only says that the symbol is
    deprecated.

    The third is an enum member with a wrapped value:

    ```python
    from frequenz.core.enum import Enum, deprecated_member

    class TaskStatus(Enum):
        OPEN = 1
        PENDING = deprecated_member(1, new_name="OPEN", since="v1.2.0")
    ```

    The extension marks the member and shows its actual value instead of the
    wrapper call, so the documentation shows `PENDING = 1`. `frequenz-core` also
    accepts `DeprecatedMember(1, new_name="OPEN", since="v1.2.0")`, and the
    extension recognizes it too.

    If you pass `new_name`, the extension builds a notice using `default_message`,
    just as it does for aliases. The notice says since which version the member
    is deprecated and links to the replacement. The link only shows the member's
    name, because it's in the same enum. A `message` passed with `new_name` only
    changes the runtime warning, not the notice.

    Without `new_name`, you should write a `Deprecated:` section in the member's
    docstring. Otherwise, the extension shows the runtime warning as the notice.
    If you pass `since`, the notice starts with "Deprecated since <since>.",
    followed by the warning.

    If you write a notice by hand, the extension uses it instead of the generated
    one. It also moves it to the top of the docstring, where a generated notice
    would go.

    Warning:
        Griffe never runs the code, so the extension can only read string
        literals written directly in the call. If it can't read something, it
        still marks the object as deprecated when it can, and leaves the missing
        information out of the notice:

        - An alias only needs its name to be a string literal to be marked. Its
          value is only shown as the target if `new_module` and `new_name` are
          string literals.
        - A symbol only needs its name to be a string literal to be marked. If
          its `replacement`, `since` or message isn't a literal, the notice
          uses whatever information the extension can read. Its `value` is
          never evaluated, only shown.
        - If an enum member's `new_name`, `since` or message isn't a literal,
          the member is still marked. The notice uses whatever information the
          extension can read. If it can read the message but not `new_name`, it
          shows the message, like for a member without `new_name`. If it can't
          read any, the notice is "Deprecated. It will be removed in a future
          release." The value is still shown without the wrapper, for example
          `CANCELLED = 1`.
        - If the enum wrapper's arguments are unpacked from `*args` or
          `**kwargs`, the member also gets the generic message. Its value is
          shown as the whole wrapper call, because the extension can't tell
          which argument is the value.
        - If a decorator's message isn't a non-empty string literal, or its
          arguments use `*args`, the object gets a generic notice.

        The extension can't mark an alias or symbol if it can't read its name.
        This happens when:

        - The entry isn't a `DeprecatedAlias(...)` or `DeprecatedSymbol(...)`
          call written directly in the
          `deprecated_symbols()` call, for example because it's stored in a
          constant or unpacked from `*args`.
        - The name isn't a string literal.
        - The positional arguments of the entry are unpacked.
        - The arguments don't match the ones of the runtime helper. The
          extension doesn't check the argument values, though.

        An invalid decorator call still marks the object with a generic notice
        and logs a warning. For example, `@deprecated` without a call, or
        `@deprecated(message="Gone")`, would fail at runtime, but still shows
        the intent to deprecate the object. A hand-written notice takes priority
        over the generic notice, but doesn't silence the invalid-call warning.

        The extension logs a warning in all these cases, so a strict build
        fails. It also logs a warning if a notice doesn't say since which
        version the object is deprecated and what to use instead, or if it
        shows the runtime warning. If you wrote the notice by hand, these
        warnings about the notice aren't logged.

        All these warnings wait until the object's docstring is parsed for
        rendering. Griffe may also visit code that isn't documented, such as
        other installed packages using the same namespace. Their problems
        shouldn't make your build fail. An alias entry that can't be read has
        no object, so its warning waits for the docstring of the module with
        the alias table. To see why something couldn't be read, use
        `mkdocs build --verbose` to show the debug logs.

        These warnings are only logged for code in `checked_packages`, which
        is `frequenz` by default. Your documentation can still show code from
        other packages, for example members inherited from a class in a
        dependency. The extension documents their deprecations the same way,
        but only logs their problems at debug level. Only their own project
        can fix them.

    To enable it, add it to the mkdocstrings Python handler:

    ```yaml
    plugins:
      - mkdocstrings:
          handlers:
            python:
              options:
                extensions:
                  - griffe_frequenz_core.deprecations
    ```

    Don't enable it alongside `griffe-warnings-deprecated`. That extension adds
    an admonition that this extension can't tell apart from a hand-written
    notice. You could get the runtime warning as your notice, or two notices.
    The extension logs a warning if both are enabled, so a strict build fails.
    To keep the other extension for decorators, set `decorator_functions` to an
    empty list. This also turns off the warning.

    By default, notices use the `deprecated` admonition kind, the same kind a
    hand-written `Deprecated:` section gets. Any admonition of the configured
    `kind` counts as a hand-written notice. For a general kind like `danger`,
    also set `match_title`, so only admonitions with the configured `title`
    count. You can change this and other settings using options:

    ```yaml
                extensions:
                  - griffe_frequenz_core.deprecations:
                      kind: danger
                      match_title: true
                      decorator_functions:
                        - warnings.deprecated
                        - typing_extensions.deprecated
                        - mypkg.compat.deprecated
                      alias_table_functions:
                        - frequenz.core.warnings.deprecated_symbols
                        - frequenz.core.warnings.deprecated_aliases
                        - mypkg.compat.moved_to
                      alias_classes:
                        - frequenz.core.warnings.DeprecatedAlias
                        - mypkg.compat.Moved
                      symbol_classes:
                        - frequenz.core.warnings.DeprecatedSymbol
                        - mypkg.compat.Gone
    ```

    Note:
        The paths of the helpers are options on purpose. If `frequenz-core`
        renames a helper, you can update the option with the new path. You don't
        need to wait for a new release of this package.

    Note:
        There is one difference from `griffe-warnings-deprecated`, on purpose.
        If `title` is empty, `griffe-warnings-deprecated` puts the message in
        the admonition title, but this extension doesn't. The notice contains a
        link to the target, which doesn't belong in a title. Please don't "fix"
        this.
    """

    # Each option is a key in `mkdocs.yml`, so we can't group them.
    def __init__(  # pylint: disable=too-many-arguments,too-many-locals
        self,
        kind: str = "deprecated",
        title: str | None = "Deprecated",
        label: str | None = "deprecated",
        *,
        match_title: bool = False,
        checked_packages: Sequence[str] = ("frequenz",),
        decorator_functions: Sequence[str] = (
            "warnings.deprecated",
            "typing_extensions.deprecated",
        ),
        alias_table_functions: Sequence[str] = (
            "frequenz.core.warnings.deprecated_symbols",
            "frequenz.core.warnings.deprecated_aliases",
        ),
        alias_classes: Sequence[str] = ("frequenz.core.warnings.DeprecatedAlias",),
        symbol_classes: Sequence[str] = ("frequenz.core.warnings.DeprecatedSymbol",),
        member_wrapper_functions: Sequence[str] = (
            "frequenz.core.enum.deprecated_member",
            "frequenz.core.enum.DeprecatedMember",
        ),
        default_message: str = "Deprecated since {since}. Use {new_link} instead.",
        show_target: bool = True,
    ) -> None:
        """Initialize the extension.

        Args:
            kind: The kind of the admonition added to the docstring. An
                admonition of this kind in the docstring is a hand-written
                notice, used instead. It must be a kind the docstring parser
                can produce: lowercase, with dashes instead of spaces.
            title: The title of that admonition. If empty, the admonition has no
                title.
            label: The label added to deprecated objects, or `None` to add no
                label.
            match_title: Whether a hand-written notice also needs `title` as
                its title (case-insensitive). Use it with a general `kind`, like
                `danger`, so other admonitions of that kind aren't taken as
                notices.
            checked_packages: The packages whose deprecation problems are
                logged as warnings. Each one also covers its subpackages. In
                other packages, problems are only logged at debug level.
            decorator_functions: The fully qualified paths of the decorators that
                deprecate a class or function. Their calls are read as if they
                were calls to `deprecated(message, /, *,
                category=DeprecationWarning, stacklevel=1)`. The message must be
                positional. The other arguments must be passed by keyword.
            alias_table_functions: The fully qualified paths of the functions that
                create a module `__getattr__` from an alias table. Their calls are
                read as if they were calls to
                `deprecated_symbols(module, /, *symbols)`: every positional
                argument after the module is an alias or symbol entry, and
                keyword arguments are ignored.
            alias_classes: The fully qualified paths of the callables that create
                one alias entry. Their calls are read as if they were calls to
                `DeprecatedAlias(name, /, *, new_module=None, new_name=None,
                since=None, message=None)`, with at least one of `new_module` and
                `new_name`. `since` and `message` are optional and independent.
            symbol_classes: The fully qualified paths of the callables that create
                one symbol entry, for a symbol deprecated where it is. Their
                calls are read as if they were calls to `DeprecatedSymbol(name,
                /, *, value, replacement=None, since=None, message=None)`.
            member_wrapper_functions: The fully qualified paths of the callables
                that wrap an enum member's value to deprecate it. They can be
                classes or functions, because calling them looks the same. Their
                calls are read as if they were calls to
                `deprecated_member(value, message=None, *, new_name=None,
                since=None)`. At least one of `message` and `new_name` is required.
            default_message: The template for notices built from `since` and a
                replacement. Used for aliases, symbols with `replacement` and
                enum members with `new_name`.
                `{old}` and `{new}` are replaced with the plain paths of the
                deprecated object and its replacement. `{new_link}` is a link to
                the replacement in code font. It only shows the name if the
                replacement is in the same module or enum. `{since}` is replaced
                with the version, as written. The result is rendered as Markdown.
                The notice appears next to the deprecated object, so it doesn't
                repeat its name.
            show_target: Whether to show an alias' value as its target, and a
                symbol's value as the one in its entry, instead of the private
                name declared for type checkers.

        Raises:
            TypeError: If one of the list options is a single string, or if
                `title`, `label` or `default_message` isn't a string.
            ValueError: If `kind` isn't a kind the docstring parser can produce,
                or if `match_title` is set and `title` is empty.
        """
        lists = {
            "checked_packages": checked_packages,
            "decorator_functions": decorator_functions,
            "alias_table_functions": alias_table_functions,
            "alias_classes": alias_classes,
            "symbol_classes": symbol_classes,
            "member_wrapper_functions": member_wrapper_functions,
        }
        for option, value in lists.items():
            # A string is a sequence of characters, so it would silently be
            # read as a list of one-letter names.
            if isinstance(value, str):
                raise TypeError(
                    f"The `{option}` option must be a list, not a string. In "
                    f"`mkdocs.yml`, write it as `{option}: [{value}]`."
                )
        _check_text("title", title, optional=True)
        _check_text("label", label, optional=True)
        _check_text("default_message", default_message)
        if (
            not isinstance(kind, str)
            or not _KIND.fullmatch(kind)
            or kind != kind.lower()
        ):
            raise ValueError(
                f"The `kind` option must be lowercase, with dashes instead of "
                f"spaces, like `deprecated` or `my-kind`, not `{kind}`. "
                f"Hand-written admonitions always get kinds in this form, so "
                f"no other kind could match them."
            )
        if match_title and not title:
            raise ValueError(
                "The `match_title` option needs a `title`. Hand-written "
                "notices can't have an empty title, so none would match."
            )
        super().__init__()
        self.kind = kind
        """The kind of the admonition added to the docstring."""
        self.title = title or ""
        """The title of the admonition added to the docstring."""
        self.label = label
        """The label added to deprecated objects."""
        self.match_title = match_title
        """Whether a hand-written notice also needs the configured title."""
        self._heading = (
            f"`{kind.capitalize()}: {self.title}`"
            if match_title
            else f"`{kind.capitalize()}:`"
        )
        """The heading of a hand-written notice, as suggested in warnings."""
        self.checked_packages = tuple(checked_packages)
        """The packages whose deprecation problems are logged as warnings."""
        self.decorator_functions = frozenset(decorator_functions)
        """The paths of the decorators that deprecate a class or a function."""
        self.alias_table_functions = frozenset(alias_table_functions)
        """The paths of the functions that create a `__getattr__` from an alias table."""
        self.alias_classes = frozenset(alias_classes)
        """The paths of the callables that create one alias entry."""
        self.symbol_classes = frozenset(symbol_classes)
        """The paths of the callables that create one symbol entry."""
        self.member_wrapper_functions = frozenset(member_wrapper_functions)
        """The paths of the callables that wrap a deprecated enum member's value."""
        self.default_message = default_message
        """The template for notices built from `since` and a replacement."""
        self.show_target = show_target
        """Whether to show an alias' target and a symbol's value."""
        self._checked: weakref.WeakSet[Extensions] = weakref.WeakSet()
        """The extension sets already checked for `griffe-warnings-deprecated`."""

    def on_module_instance(self, *, agent: Any, **kwargs: Any) -> None:
        """Warn once per extension set if both decorator extensions are enabled.

        Args:
            agent: The visitor or inspector creating the module.
            **kwargs: Other arguments passed by Griffe, not used.
        """
        extensions = getattr(agent, "extensions", None)
        if (
            not self.decorator_functions
            or not isinstance(extensions, Extensions)
            or extensions in self._checked
        ):
            return
        self._checked.add(extensions)
        # Griffe has no public API to list loaded extensions. Skip the check
        # if the private attribute changes. Tests check that it still works.
        for extension in getattr(extensions, "_extensions", ()):
            if type(extension).__module__.partition(".")[0] == (
                "griffe_warnings_deprecated"
            ):
                _logger.warning(
                    "griffe_warnings_deprecated is enabled too. Both extensions "
                    "document `@deprecated`, which can produce duplicate or "
                    "incorrect notices. Remove griffe_warnings_deprecated from "
                    "the extensions list, or set `decorator_functions` to an "
                    "empty list to keep using it for decorators."
                )
                return

    def on_class_instance(self, *, cls: Class, **kwargs: Any) -> None:
        """Mark the class if it is decorated as deprecated.

        Args:
            cls: The class just created.
            **kwargs: Other arguments passed by Griffe, not used.
        """
        self._mark_decorated(cls, cls.decorators)

    def on_function_instance(self, *, func: Function, **kwargs: Any) -> None:
        """Mark the function or method if it is decorated as deprecated.

        mkdocstrings doesn't show the docstrings of overloads, property setters
        or deleters. Put their notices in the function or property's docstring
        instead. Griffe visits overloads before the function, so we keep their
        messages until it is created.

        Args:
            func: The function just created.
            **kwargs: Other arguments passed by Griffe, not used.
        """
        owner = None if func.parent is None else func.parent.members.get(func.name)
        if isinstance(owner, Attribute) and (
            func is owner.setter or func is owner.deleter
        ):
            part = "its setter" if func is owner.setter else "its deleter"
            read = self._flag_part(func)
            if read is not None:
                self._note_part(owner, part, *read)
            return
        if any(d.callable_path in _OVERLOAD_DECORATORS for d in func.decorators):
            read = self._flag_part(func)
            if read is not None:
                func.extra[_NAMESPACE]["part_notice"] = read
            return
        self._mark_decorated(func, func.decorators)
        for overload in func.overloads or ():
            read = overload.extra[_NAMESPACE].get("part_notice")
            if read is not None:
                self._note_part(func, "an overload", *read)

    def on_attribute_instance(
        self, *, node: Any, attr: Attribute, **kwargs: Any
    ) -> None:
        """Mark the property if its getter is decorated as deprecated.

        Griffe turns the getter into an attribute. It keeps the docstring and
        labels, but not the decorators, so we read those from the syntax tree.

        Args:
            node: The node the attribute was created from.
            attr: The attribute just created.
            **kwargs: Other arguments passed by Griffe, not used.
        """
        if "property" not in attr.labels or not isinstance(
            node, (ast.FunctionDef, ast.AsyncFunctionDef)
        ):
            return
        if attr.parent is None:
            return
        decorators = []
        for decorator_node in node.decorator_list:
            value = safe_get_expression(
                decorator_node, parent=attr.parent, parse_strings=False
            )
            if value is not None:
                decorators.append(
                    Decorator(
                        value,
                        lineno=decorator_node.lineno,
                        endlineno=decorator_node.end_lineno,
                    )
                )
        self._mark_decorated(attr, decorators)

    def _mark_decorated(self, obj: Object, decorators: Iterable[Decorator]) -> None:
        """Mark an object if one of its decorators deprecates it.

        Args:
            obj: The decorated object.
            decorators: Its decorators.
        """
        decorator = next(
            (d for d in decorators if d.callable_path in self.decorator_functions),
            None,
        )
        if decorator is None:
            return
        message, problem, invalid = self._read_decorator(obj, decorator)
        if invalid is not None:
            self._warn_later(obj, *invalid)
        self._mark(
            obj,
            _generic_message() if message is None else message,
            problem=problem,
            generic=message is None,
        )

    def _flag_part(self, func: Function) -> _DecoratorMessage | None:
        """Mark a deprecated overload, property setter or deleter.

        It gets the label and the `deprecated` field, but no notice, since its
        docstring is never shown.

        Args:
            func: The overload or accessor.

        Returns:
            What could be read from the decorator, or `None` if there is no
                recognized deprecation decorator. If another extension could
                read the message, it's used instead.
        """
        decorator = next(
            (d for d in func.decorators if d.callable_path in self.decorator_functions),
            None,
        )
        if decorator is None:
            return None
        read = self._read_decorator(func, decorator)
        if read.message is None and isinstance(func.deprecated, str):
            # Another extension could read the message, so use that one.
            read = read._replace(message=func.deprecated)
        func.deprecated = _generic_message() if read.message is None else read.message
        if self.label:
            func.labels.add(self.label)
        return read

    def _note_part(  # pylint: disable=too-many-arguments
        self,
        owner: Object,
        part: str,
        message: str | None,
        problem: str | None,
        invalid: tuple[Any, ...] | None,
    ) -> None:
        """Add a notice for a deprecated part to its function or property.

        Don't mark the whole object as deprecated, and leave a hand-written
        notice where it was written. Without one, combine this message with
        those of the other deprecated parts.

        The part's own docstring is never shown, so a warning about an invalid
        call waits for the owner's docstring. It's logged even if the owner
        has a hand-written notice, or is deprecated as a whole.

        Args:
            owner: The function or property the part belongs to.
            part: Which part is deprecated, as in "an overload".
            message: The part's message, or `None` if it can't be read.
            problem: Why the notice needs to be written by hand.
            invalid: The arguments of the warning about an invalid decorator
                call, for `_warn()`, if there is one.
        """
        if invalid is not None:
            self._warn_later(owner, *invalid)
        if owner.deprecated:
            # The notice of the whole object covers its parts too.
            return
        entry = _Part(
            part, _PART_NOTICES[part] if message is None else message, problem
        )
        state = owner.extra[_NAMESPACE]
        parts: _Parts | None = state.get("parts")
        if parts is None:
            parts = state["parts"] = _Parts(owner.path, [entry])
            _add_notice(owner, functools.partial(self._place_parts, parts))
            return
        parts.parts.append(entry)
        if parts.admonition is not None:
            # Another extension parsed the docstring before Griffe visited this
            # part, so update the notice that is already there.
            self._warn_part(parts.path, entry)
            parts.admonition.value.description = parts.text()

    def _place_parts(self, parts: _Parts, sections: list[DocstringSection]) -> None:
        """Add one notice for an object's deprecated parts.

        Args:
            parts: The object's deprecated parts.
            sections: The parsed sections of the object's docstring.
        """
        parts.admonition = None
        if self._handwritten_notice(sections) is not None:
            return
        for entry in parts.parts:
            self._warn_part(parts.path, entry)
        parts.admonition = DocstringSectionAdmonition(
            kind=self.kind, text=parts.text(), title=self.title
        )
        sections.insert(0, parts.admonition)

    def _warn_part(self, path: str, entry: _Part) -> None:
        """Warn that a deprecated part needs a hand-written notice.

        Args:
            path: The path of the part's function or property.
            entry: The deprecated part.
        """
        if entry.problem is None:
            return
        self._warn(
            "%s: %s is deprecated, and %s. Write a %s section in the docstring "
            "saying which part is deprecated.",
            path,
            entry.part,
            entry.problem,
            self._heading,
        )

    def _warn(self, message: str, path: str, *args: Any) -> None:
        """Log a problem with a deprecation.

        Only log it as a warning if the object is in a checked package, so a
        strict build fails. Other packages can only be fixed by their own
        projects, so log it at debug level instead.

        Args:
            message: The log message, starting with `%s` for the path.
            path: The path of the object, or of the module for alias tables.
            *args: The other arguments for the log message.
        """
        checked = any(
            path == package or path.startswith(f"{package}.")
            for package in self.checked_packages
        )
        # Report the line of the caller, not this one.
        _logger.log(
            logging.WARNING if checked else logging.DEBUG,
            message,
            path,
            *args,
            stacklevel=2,
        )

    def _warn_later(self, obj: Object, message: str, path: str, *args: Any) -> None:
        """Log a problem with a deprecation when the docstring is parsed.

        Griffe also visits code that isn't documented, so wait until the
        docstring is parsed for rendering, like for notices.

        Args:
            obj: The object whose docstring is parsed before logging. For
                problems with alias entries, the module with the alias table.
            message: The log message, starting with `%s` for the path.
            path: The path of the object, or of the module for alias tables.
            *args: The other arguments for the log message.
        """
        _add_notice(obj, lambda _: self._warn(message, path, *args))

    def _read_decorator(self, obj: Object, decorator: Decorator) -> _DecoratorMessage:
        """Read the message of a deprecation decorator.

        Args:
            obj: The decorated object, used in log messages.
            decorator: The deprecation decorator.

        Returns:
            What could be read from the decorator.
        """
        call = decorator.value
        if not isinstance(call, ExprCall):
            # The object itself would be taken for the message.
            return _DecoratorMessage(
                None,
                None,
                (
                    "%s: `@%s` needs to be called with a message, so the object "
                    "gets a generic notice",
                    obj.path,
                    call,
                ),
            )
        unreadable = _DecoratorMessage(
            None,
            "the deprecation message can't be read, so a generic notice is shown",
        )
        if any(isinstance(argument, ExprVarPositional) for argument in call.arguments):
            _logger.debug(
                "%s: the deprecation decorator uses `*args`, so the object "
                "gets a generic notice",
                obj.path,
            )
            return unreadable
        node = _decorator_message(call)
        if node is None:
            return _DecoratorMessage(
                None,
                None,
                (
                    "%s: the deprecation decorator's arguments don't match "
                    "`deprecated(message, /, *, category=DeprecationWarning, "
                    "stacklevel=1)`, so the object gets a generic notice",
                    obj.path,
                ),
            )
        message = _literal(node)
        if not isinstance(message, str) or not message.strip():
            _logger.debug(
                "%s: the deprecation message isn't a non-empty string literal, so the "
                "object gets a generic notice",
                obj.path,
            )
            return unreadable
        # The decorator only takes the runtime warning, written for a terminal.
        return _DecoratorMessage(
            message,
            "there is no notice written for the documentation, so the runtime "
            "warning is shown instead",
        )

    def on_module_members(self, *, mod: Module, **kwargs: Any) -> None:
        """Mark every name in the module's alias table, if it has one.

        Args:
            mod: The module whose members were just collected.
            **kwargs: Other arguments passed by Griffe, not used.
        """
        call = self._alias_table_call(mod)
        if call is None:
            return
        for entry in self._alias_entries(mod, call):
            member = mod.members.get(entry.name)
            if not isinstance(member, Attribute):
                # It isn't declared at all, or it's declared by an import like
                # `from new import New as Old` under `TYPE_CHECKING`.
                _logger.debug(
                    "%s.%s: the name isn't declared as an attribute for type "
                    "checkers, adding one",
                    mod.path,
                    entry.name,
                )
                member = Attribute(entry.name, parent=mod)
                mod.set_member(entry.name, member)
            if isinstance(entry, _SymbolEntry):
                self._mark_symbol(mod, member, entry)
            else:
                self._mark_alias(mod, member, entry)

    def _mark_alias(self, mod: Module, member: Attribute, entry: _AliasEntry) -> None:
        """Mark an alias using the information we can read from its entry.

        Args:
            mod: The module with the alias table.
            member: The alias to mark.
            entry: Its entry in the table.
        """
        # Only `since` and the target affect the notice. `message` is for
        # the runtime warning, which is shown in a terminal.
        text, problem, fix = self._notice(
            f"{mod.path}.{entry.name}",
            entry.new,
            local=entry.local,
            since=entry.since,
            since_given=entry.since_given,
            unknown_since="because `since` can't be read",
            unknown_new="because the target can't be read",
        )
        if self.show_target:
            if entry.new is None:
                self._warn_later(
                    member,
                    "%s.%s: the target of the alias can't be read, so its "
                    "value is shown as written",
                    mod.path,
                    entry.name,
                )
            else:
                member.value = ExprName(entry.new)
        self._mark(member, text, problem=problem, fix=fix, generic=problem is not None)

    def _mark_symbol(self, mod: Module, member: Attribute, entry: _SymbolEntry) -> None:
        """Mark a symbol using the information we can read from its entry.

        Args:
            mod: The module with the table.
            member: The symbol to mark.
            entry: Its entry in the table.
        """
        old = f"{mod.path}.{entry.name}"
        if self.show_target:
            if entry.value is None:
                self._warn_later(
                    member,
                    "%s: the value of the symbol can't be read, so it's shown as "
                    "written",
                    old,
                )
            else:
                member.value = self._symbol_value(mod, entry.value)
        warning = (
            None
            if entry.message is None
            else _symbol_warning(entry.message, old=old, replacement=entry.replacement)
        )
        if entry.replacement is None and warning is not None:
            # Without a readable `replacement`, only the runtime warning can
            # tell the reader what to do. Show it, even though it's for a
            # terminal. `since` isn't part of the warning, so we add the
            # version before it if we know it.
            self._mark(
                member,
                (
                    warning
                    if entry.since is None
                    else f"Deprecated since {entry.since}. {warning}"
                ),
                problem="there is no notice written for the documentation, "
                "so the runtime warning is shown instead",
            )
            return
        if entry.replacement_given:
            unknown_new = "because `replacement` can't be read"
        elif entry.message_given:
            unknown_new = (
                "because `replacement` isn't given and `message` can't be read"
            )
        else:
            unknown_new = "because `replacement` isn't given"
        # As for aliases, `message` only changes the runtime warning if the
        # notice can link the replacement.
        text, problem, fix = self._notice(
            old,
            entry.replacement,
            local=(
                entry.replacement is not None
                and entry.replacement.rpartition(".")[0] == mod.path
            ),
            since=entry.since,
            since_given=entry.since_given,
            unknown_since="because `since` can't be read",
            unknown_new=unknown_new,
        )
        self._mark(member, text, problem=problem, fix=fix, generic=problem is not None)

    @staticmethod
    def _symbol_value(mod: Module, value: Any) -> Any:
        """Return the value to show for a symbol.

        The symbol's value usually lives in a private attribute of the module,
        because the module can't define the deprecated name itself. Readers
        can't see private attributes, so show what the attribute holds.

        Args:
            mod: The module with the table.
            value: The expression passed as `value` in the entry.

        Returns:
            The value of the private attribute `value` points to, if it points
                to one in the same module. Otherwise, `value` as written.
        """
        if isinstance(value, ExprName) and value.name.startswith("_"):
            private = mod.members.get(value.name)
            if isinstance(private, Attribute) and private.value is not None:
                return private.value
        return value

    # Aliases and enum members give different reasons for what they can't read,
    # so the caller has to pass them.
    def _notice(  # pylint: disable=too-many-arguments
        self,
        old: str,
        new: str | None,
        *,
        local: bool,
        since: str | None,
        since_given: bool,
        unknown_since: str,
        unknown_new: str,
    ) -> tuple[str, str | None, str]:
        """Build a notice from `since` and the replacement.

        If either argument is missing or can't be read, use a generic notice
        with the information we have.

        Args:
            old: The fully qualified path of the deprecated object.
            new: The fully qualified path of its replacement, or `None` if it
                can't be read.
            local: Whether the replacement is in the same module or enum.
                If so, the link only shows the replacement's name.
            since: The version the object is deprecated since, or `None` if it
                isn't given or can't be read.
            since_given: Whether `since` is passed. If not, the warning says
                so, and suggests passing it.
            unknown_since: The reason the version is unknown even though
                `since` is passed. Included in the warning if `since` is `None`.
            unknown_new: The reason the replacement is unknown. Included in the
                warning if `new` is `None`.

        Returns:
            The notice, why it's incomplete, or `None` if it's complete, and how
                to fix it. A notice is complete if it says everything the
                deprecations guide asks for.
        """
        fix = f"Write a {self._heading} section in the docstring"
        link = None if new is None else _link(new, local=local)
        if since is not None and link is not None:
            try:
                # `since` is a value, not part of the template, so we insert
                # it as written, even if it has braces.
                return (
                    self.default_message.format(
                        old=old, new=new, new_link=link, since=since
                    ),
                    None,
                    fix,
                )
            except (AttributeError, IndexError, KeyError, ValueError):
                return (
                    _generic_message(since=since, new_link=link),
                    "the `default_message` option can only use {old}, {new}, "
                    "{new_link} and {since}, so a generic notice is shown",
                    fix,
                )
        missing = []
        if since is None:
            reason = unknown_since if since_given else "because `since` isn't given"
            missing.append(f"since which version it is deprecated, {reason}")
            if not since_given and link is not None:
                fix = (
                    f"Pass `since` or write a {self._heading} section in the docstring"
                )
        if link is None:
            missing.append(f"what to use instead, {unknown_new}")
        return (
            _generic_message(since=since, new_link=link),
            f"the notice can't say {', nor '.join(missing)}",
            fix,
        )

    def on_class_members(self, *, cls: Class, **kwargs: Any) -> None:
        """Mark every wrapped enum member of the class, if it has any.

        Args:
            cls: The class whose members were just collected.
            **kwargs: Other arguments passed by Griffe, not used.
        """
        for member in cls.members.values():
            value = getattr(member, "value", None)
            if not isinstance(member, Attribute) or not isinstance(value, ExprCall):
                continue
            if value.canonical_path not in self.member_wrapper_functions:
                continue
            # Once an argument is unpacked, we can't tell which argument is
            # which. In `deprecated_member(*ARGS, "...")`, for example, the
            # first argument isn't necessarily the value. The member is still
            # deprecated, so we mark it, but we leave the call as written.
            if any(
                isinstance(argument, (ExprVarPositional, ExprVarKeyword))
                for argument in value.arguments
            ):
                self._warn_later(
                    member,
                    "%s: the deprecation wrapper's arguments are unpacked, so "
                    "its value is shown as the whole call",
                    member.path,
                )
                self._mark(
                    member,
                    _generic_message(),
                    problem="the deprecation message can't be read, so a generic "
                    "notice is shown",
                    generic=True,
                )
                continue
            arguments = _wrapper_arguments(value)
            if arguments is None:
                # This call would fail at runtime, so it doesn't deprecate
                # anything.
                self._warn_later(
                    member,
                    "%s: the deprecation wrapper's arguments don't match "
                    "`deprecated_member(value, message=None, *, new_name=None, "
                    "since=None)`, which needs `message` or `new_name`, so the "
                    "member isn't marked",
                    member.path,
                )
                continue
            # Show the member's actual value, not the wrapper call, even if we
            # can't read the other arguments. We know the value either way.
            member.value = arguments.value
            self._mark_member(cls, member, arguments)

    def _mark_member(
        self, cls: Class, member: Attribute, arguments: _WrapperArguments
    ) -> None:
        """Mark a wrapped enum member using the information we can read.

        Args:
            cls: The enum the member belongs to.
            member: The member to mark.
            arguments: The arguments of its wrapper call.
        """
        since = None if arguments.since is None else _string(arguments.since)
        if arguments.since is not None and since is None:
            _logger.debug(
                "%s: `since` isn't a string literal, documenting what can be read",
                member.path,
            )
        new_name = None if arguments.new_name is None else _string(arguments.new_name)
        if arguments.new_name is not None and new_name is None:
            _logger.debug(
                "%s: `new_name` isn't a string literal, documenting what can be read",
                member.path,
            )
        message = None if arguments.message is None else _string(arguments.message)
        if new_name is not None or (arguments.new_name is not None and message is None):
            # As for aliases, `message` only changes the runtime warning. We
            # only show it if we can't read `new_name`, because then it's the
            # only thing that can say what to use instead.
            text, problem, fix = self._notice(
                member.path,
                None if new_name is None else f"{cls.path}.{new_name}",
                local=True,
                since=since,
                since_given=arguments.since is not None,
                unknown_since="because `since` isn't a string literal",
                unknown_new="because `new_name` isn't a string literal",
            )
            self._mark(
                member, text, problem=problem, fix=fix, generic=problem is not None
            )
            return
        if message is not None:
            # Without a readable `new_name`, only the runtime warning can tell
            # the reader what to use instead. Show it, even though it's for a
            # terminal. `since` isn't part of the warning, so we add the
            # version before it if we know it.
            self._mark(
                member,
                message if since is None else f"Deprecated since {since}. {message}",
                problem="there is no notice written for the documentation, "
                "so the runtime warning is shown instead",
            )
            return
        _logger.debug(
            "%s: the deprecation message isn't a string literal, so the "
            "member is marked with a generic notice",
            member.path,
        )
        self._mark(
            member,
            _generic_message(since=since),
            problem="the deprecation message isn't a string literal, so a "
            "generic notice is shown",
            generic=True,
        )

    def _alias_table_call(self, mod: Module) -> ExprCall | None:
        """Return the module's alias table call, if it has one.

        Args:
            mod: The module to look at.

        Returns:
            The call assigned to the module's `__getattr__`, or `None` if the
            module has no `__getattr__`, or if it isn't created by an alias
            table function.
        """
        value = getattr(mod.members.get("__getattr__"), "value", None)
        if isinstance(value, ExprCall) and value.canonical_path in (
            self.alias_table_functions
        ):
            return value
        return None

    def _alias_entries(
        self, mod: Module, call: ExprCall
    ) -> list[_AliasEntry | _SymbolEntry]:
        """Get the entries from an alias table call.

        The first positional argument is the module name, so it's skipped. Every
        other positional argument must be an alias or symbol entry call. Keyword arguments
        are ignored, because they can't be entries.

        Args:
            mod: The module where the call was found, used in log messages.
            call: The alias table call to read.

        Returns:
            Every entry whose name can be read, in the order they were written.
        """
        entries: list[_AliasEntry | _SymbolEntry] = []
        module_seen = False
        for argument in call.arguments:
            if isinstance(argument, (ExprKeyword, ExprVarKeyword)):
                continue
            if isinstance(argument, ExprVarPositional):
                # Only `module` could be in there, so we stop skipping the first
                # argument. A module name is never an entry anyway.
                module_seen = True
                self._warn_later(
                    mod,
                    "%s: the entries in `%s` are unpacked, so they aren't marked",
                    mod.path,
                    argument,
                )
                continue
            if not module_seen:
                module_seen = True
                continue
            entry = self._entry(mod, argument)
            if entry is not None:
                entries.append(entry)
        return entries

    def _entry(self, mod: Module, node: Any) -> _AliasEntry | _SymbolEntry | None:
        """Read as much as possible from one entry of an alias table.

        Args:
            mod: The module where the entry was found, used in log messages.
            node: The expression passed as the entry.

        Returns:
            The information read from the entry, or `None` if it's skipped.
        """
        path = node.canonical_path if isinstance(node, ExprCall) else None
        if path in self.alias_classes:
            return self._alias_entry(mod, node)
        if path in self.symbol_classes:
            return self._symbol_entry(mod, node)
        self._warn_later(
            mod,
            "%s: the entry `%s` isn't a call to a known alias or symbol class, "
            "so it's skipped",
            mod.path,
            node,
        )
        return None

    def _alias_entry(self, mod: Module, node: ExprCall) -> _AliasEntry | None:
        """Read as much as possible from one alias entry.

        The extension only needs the name to mark the alias. The target and
        `since` are only read if they are string literals. The message is never
        read.

        Args:
            mod: The module where the entry was found, used in log messages.
            node: The expression passed as the entry.

        Returns:
            The information read from the entry. If the name can't be read, or the
                arguments don't match the ones of `DeprecatedAlias`, `None`.
        """
        if self._positional_arguments_are_unpacked(mod, node, "alias"):
            return None
        if any(isinstance(argument, ExprVarKeyword) for argument in node.arguments):
            name = self._name_with_unpacked_keywords(mod, node, "alias")
            return None if name is None else _AliasEntry(name, None, False, None, True)
        arguments = _alias_entry_arguments(node)
        if arguments is None:
            # This call would fail at runtime, so it doesn't deprecate anything.
            self._warn_later(
                mod,
                "%s: the alias entry `%s` needs a positional name, `new_module`, "
                "`new_name` or both, and only accepts `since` and `message` "
                "as extra arguments, so it's skipped",
                mod.path,
                node,
            )
            return None
        name_node, *other_nodes = arguments
        name = _string(name_node)
        if name is None:
            self._warn_later(
                mod,
                "%s: the name of the alias entry `%s` isn't a string literal, so "
                "it's skipped",
                mod.path,
                node,
            )
            return None
        # The message is only used for the runtime warning, so we never read it.
        new_module, new_name, since = (
            None if other is None else _string(other) for other in other_nodes[:3]
        )
        unreadable = [
            other is not None and value is None
            for other, value in zip(other_nodes, (new_module, new_name, since))
        ]
        if any(unreadable):
            _logger.debug(
                "%s: an argument of the alias entry `%s` isn't a string literal, "
                "so only the rest is documented",
                mod.path,
                node,
            )
        # Like at runtime: without `new_module`, the object is still in this
        # module, and without `new_name`, it kept its name.
        new = (
            None
            if unreadable[0] or unreadable[1]
            else f"{new_module or mod.path}.{new_name or name}"
        )
        return _AliasEntry(
            name, new, new_module in (None, mod.path), since, other_nodes[2] is not None
        )

    def _symbol_entry(self, mod: Module, node: ExprCall) -> _SymbolEntry | None:
        """Read as much as possible from one symbol entry.

        The extension only needs the name to mark the symbol. The replacement,
        `since` and the message are only read if they are string literals. The
        value is never evaluated, only shown.

        Args:
            mod: The module where the entry was found, used in log messages.
            node: The entry call.

        Returns:
            The information read from the entry. If the name can't be read, or the
                arguments don't match the ones of `DeprecatedSymbol`, `None`.
        """
        if self._positional_arguments_are_unpacked(mod, node, "symbol"):
            return None
        if any(isinstance(argument, ExprVarKeyword) for argument in node.arguments):
            name = self._name_with_unpacked_keywords(mod, node, "symbol")
            if name is None:
                return None
            return _SymbolEntry(name, None, None, True, None, True, None, True)
        arguments = _symbol_entry_arguments(node)
        if arguments is None:
            # This call would fail at runtime, so it doesn't deprecate anything.
            self._warn_later(
                mod,
                "%s: the symbol entry `%s` needs a positional name and `value`, "
                "and only accepts `replacement`, `since` and `message` as extra "
                "arguments, so it's skipped",
                mod.path,
                node,
            )
            return None
        name_node, value, *other_nodes = arguments
        name = _string(name_node)
        if name is None:
            self._warn_later(
                mod,
                "%s: the name of the symbol entry `%s` isn't a string literal, so "
                "it's skipped",
                mod.path,
                node,
            )
            return None
        replacement, since, message = (
            None if other is None else _string(other) for other in other_nodes
        )
        if any(
            other is not None and read is None
            for other, read in zip(other_nodes, (replacement, since, message))
        ):
            _logger.debug(
                "%s: an argument of the symbol entry `%s` isn't a string literal, "
                "so only the rest is documented",
                mod.path,
                node,
            )
        return _SymbolEntry(
            name,
            value,
            replacement,
            other_nodes[0] is not None,
            since,
            other_nodes[1] is not None,
            message,
            other_nodes[2] is not None,
        )

    def _positional_arguments_are_unpacked(
        self, mod: Module, node: ExprCall, kind: str
    ) -> bool:
        """Return whether an entry unpacks `*args`, and warn if it does.

        The name could be in there, so the entry can't be marked.

        Args:
            mod: The module where the entry was found, used in log messages.
            node: The entry call.
            kind: The kind of entry, "alias" or "symbol", used in log messages.

        Returns:
            Whether the entry has to be skipped.
        """
        if not any(
            isinstance(argument, ExprVarPositional) for argument in node.arguments
        ):
            return False
        self._warn_later(
            mod,
            "%s: the arguments of the %s entry `%s` are unpacked, so it's skipped",
            mod.path,
            kind,
            node,
        )
        return True

    def _name_with_unpacked_keywords(
        self, mod: Module, node: ExprCall, kind: str
    ) -> str | None:
        """Read the name of an entry with unpacked keyword arguments.

        Any keyword argument could be in the `**kwargs`, so the extension can only
        read the name.

        Args:
            mod: The module where the entry was found, used in log messages.
            node: The entry call.
            kind: The kind of entry, "alias" or "symbol", used in log messages.

        Returns:
            The name, or `None` if it can't be read.
        """
        positional = [
            argument
            for argument in node.arguments
            if not isinstance(argument, (ExprKeyword, ExprVarKeyword))
        ]
        name = _literal(positional[0]) if len(positional) == 1 else None
        if not isinstance(name, str):
            self._warn_later(
                mod,
                "%s: the arguments of the %s entry `%s` are unpacked, so it's skipped",
                mod.path,
                kind,
                node,
            )
            return None
        _logger.debug(
            "%s: the keyword arguments of the %s entry `%s` are unpacked, so "
            "only its name is documented",
            mod.path,
            kind,
            node,
        )
        return name

    def _mark(
        self,
        member: Object,
        text: str,
        *,
        problem: str | None = None,
        fix: str | None = None,
        generic: bool = False,
    ) -> None:
        """Mark one object as deprecated and schedule its notice.

        If the docstring has a hand-written notice, it's used instead of `text`.
        It's also moved to the top of the docstring, where a generated notice
        would go. Add the notice and log any warnings when the docstring is
        parsed.

        Args:
            member: The object to mark.
            text: The notice.
            problem: Why the notice is incomplete, if it is. It's logged as a
                warning, unless there is a hand-written notice.
            fix: How to fix the problem, added to the warning. By default, it
                asks for a hand-written notice.
            generic: Whether `text` is the generic notice. If it is, and another
                extension already set a message, that message is used instead,
                also as the notice.
        """
        if generic and isinstance(member.deprecated, str):
            # Another extension could read the message, so we show that one,
            # and nothing is missing from the docs.
            text, problem = member.deprecated, None
        if fix is None:
            fix = f"Write a {self._heading} section in the docstring"
        member.deprecated = text
        if self.label:
            member.labels.add(self.label)
        _add_notice(
            member,
            functools.partial(self._place_notice, member.path, text, problem, fix),
        )

    def _place_notice(
        self,
        path: str,
        text: str,
        problem: str | None,
        fix: str,
        sections: list[DocstringSection],
    ) -> None:
        """Add a deprecation notice to the parsed docstring sections.

        Args:
            path: The object's path, used in warnings.
            text: The notice.
            problem: Why the notice is incomplete, or `None` if it's complete.
            fix: How to fix the problem, added to the warning.
            sections: The parsed sections of the object's docstring.
        """
        written = self._handwritten_notice(sections)
        if written is not None:
            # A docstring must start with its summary, so the hand-written notice
            # can't be at the top in the source. We move it there, so it's in the
            # same place as the generated notices.
            sections.insert(0, sections.pop(written))
            return
        if problem is not None:
            # The documentation says less than the guide asks for, so a strict
            # build should fail.
            self._warn("%s: %s. %s to fix this.", path, problem, fix)
        sections.insert(
            0,
            DocstringSectionAdmonition(kind=self.kind, text=text, title=self.title),
        )

    def _handwritten_notice(self, sections: list[DocstringSection]) -> int | None:
        """Find a hand-written deprecation notice in a docstring.

        A hand-written notice is an admonition of the configured kind. If
        `match_title` is set, its title must also be the configured title
        (case-insensitive). A numpy-style `Deprecated` section always counts,
        because it isn't an admonition and has no kind.

        Args:
            sections: The parsed sections of the docstring.

        Returns:
            The index of the first hand-written notice, or `None` if there is
                none.
        """
        for index, section in enumerate(sections):
            if section.kind is DocstringSectionKind.deprecated:
                return index
            if (
                section.kind is DocstringSectionKind.admonition
                and getattr(section.value, "annotation", None) == self.kind
                and (
                    not self.match_title
                    or str(getattr(section, "title", "")).strip().lower()
                    == self.title.strip().lower()
                )
            ):
                return index
        return None
