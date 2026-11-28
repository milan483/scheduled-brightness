"""Small immutable record helpers with constructor validation preserved."""


class ValidatedRecord:
    """Restore constructor validation for namedtuple factory methods."""

    __slots__ = ()

    def _replace(self, **changes):
        if any(name not in self._fields for name in changes):
            unknown = sorted(name for name in changes if name not in self._fields)
            raise ValueError(f"Got unexpected field names: {unknown!r}")
        return type(self)(*(changes.get(name, getattr(self, name)) for name in self._fields))

    @classmethod
    def _make(cls, iterable):
        values = tuple(iterable)
        if len(values) != len(cls._fields):
            raise TypeError(f"Expected {len(cls._fields)} arguments, got {len(values)}")
        return cls(*values)

    def __eq__(self, other):
        return type(other) is type(self) and tuple.__eq__(self, other)

    __hash__ = tuple.__hash__
