"""Language names describe code. They are never shell commands or executable paths."""
import re
from typing import Annotated

from pydantic import BeforeValidator, StringConstraints

ALIASES = {
    "js": "javascript", "ts": "typescript", "py": "python", "python3": "python",
    "c++": "cpp", "c#": "csharp", "f#": "fsharp", "golang": "go", "rs": "rust",
    "jsx": "javascriptreact", "tsx": "typescriptreact", "sh": "shellscript",
    "bash": "shellscript", "shell": "shellscript", "zsh": "shellscript",
    "objc": "objective-c", "objective-c++": "objective-cpp", "vb.net": "vb",
    "rb": "ruby", "kt": "kotlin", "ps1": "powershell", "md": "markdown",
    "yml": "yaml", "vue.js": "vue", "node.js": "javascript",
}
KNOWN = set("""
python javascript java c cpp csharp fsharp typescript go rust swift kotlin ruby php lua perl
sql mysql postgresql sqlite julia matlab scala dart r html css sass scss less vue svelte
groovy powershell haskell ocaml zig nim fortran pascal assembly asm erlang elixir clojure
haskell cobol scheme lisp racket solidity move protobuf graphql markdown json yaml xml
toml latex verilog systemverilog vhdl gdscript dockerfile makefile cuda bat apex ada
""".split()) | set(ALIASES) | set(ALIASES.values())


def canonical(value):
    if not isinstance(value, str):
        return value
    name = value.strip().lower()
    return ALIASES.get(name, name)


Language = Annotated[str, StringConstraints(pattern=r"^[a-z0-9][a-z0-9_.+#-]{0,63}$"),
                     BeforeValidator(canonical)]

# Accept familiar names freely. For uncommon ids require a clear instruction to avoid
# treating words in "how to optimize" or "用 API 调用" as target languages.
_TARGET = re.compile(
    r"(?P<verb>使用|用|改成|改为|转为|换成|转换成|换到|翻译成|改写成|转成|转换为|重写成|"
    r"\b(?:in|to|using)\s+)\s*(?P<name>[a-z][a-z0-9_+#.-]{0,63})(?![a-z0-9_+#-])", re.I
)


def detect_target(text: str) -> str | None:
    target = None
    for match in _TARGET.finditer(text):
        name = match["name"].lower().rstrip(".")
        if name in KNOWN or (
            name not in {"api", "http", "sdk", "rest", "for", "while", "if", "o", "map"}
            and re.match(r"\s*(?:语言|实现|编写|重写|写一个|写个|版)", text[match.end():])
        ):
            target = canonical(name)
    return target
