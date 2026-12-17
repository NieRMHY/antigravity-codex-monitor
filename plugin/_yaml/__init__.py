"""Parser and composer from PyYAML 6.0.3 (MIT, see LICENSE). No object construction."""
from .reader import Reader
from .scanner import Scanner
from .parser import Parser
from .composer import Composer
from .resolver import BaseResolver
from .error import YAMLError as YAMLError


class Document(Reader, Scanner, Parser, Composer, BaseResolver):
    def __init__(self, text):
        for part in self.__class__.__bases__:
            part.__init__(self, text) if part is Reader else part.__init__(self)
