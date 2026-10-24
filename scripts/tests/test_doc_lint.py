#!/usr/bin/env python3
# 文档回归闸门：L1 防入口漂移，L2 防归档冒充现行，L3 防已证伪说法复活，
# L4 只钉少量跨文档参数；它不是 Markdown 解析器，也不验证任意自然语言。
# 扫描自有 *.md；根目录 venv/ 整目录排除，只有根目录 history/ 不做 L1/L3。
# L2 仅检查 history/ 的归档 .md；任一祖先目录名前缀 backups、
# pre-restructure-、v2-archive-、concert-residue-，或备份文件名以 .bak-/.bak
# 结尾时豁免。也识别 xxx.bak.md / xxx.bak-.md 的同名备份 stem。
# 不因目录内容陈旧而扩大豁免；L3 只豁免同一行含 退休/废弃/归档/history/历史。
# L1 Markdown 相对链接按引用文件所在目录解析（标准链接语义，../ 真正上跳）；
# 代码中的字面路径按技能根解析，因为它们描述仓库位置而非链接。
# 两类均跳过含 < > * %( 的模板、外链和纯锚点；越出技能根不判死链，-v 显示越界跳过。
# 自测复制完整树：md 独立复制，非 md 优先硬链接以免重拷模型；仅 unlink
# 副本文件再恢复，不修改共享 inode。真实树红灯不屏蔽：恢复须回到精确基线。

# L5 审计 83 条缺陷中 31 条「过时」，几乎全部来自写死源码行号后漂移；日志摘录属证据，不该一起禁。
# L5 只查非 history/ 的 md/bat，围栏与迁移行豁免；L7 静态检查 scripts/ 用户文案。

# L6 显式配置必需生成块并逐字比对静态声明，避免启发式匹配自然语言。
# 不能证明 help 或正文语义正确；未解析表达式明确保留未知。

import argparse
import ast
import json
import os
from pathlib import Path
import re
import shutil
import sys
import tempfile
from urllib.parse import unquote, urlsplit

L3_TERMS = ("<python>", "<venv python>", "<downloader>", "tools/pget.py")
ANDROID_REQUIRED = False
L3_REQUIRED_PHRASES = ("必须使用 player_client=android",) if ANDROID_REQUIRED else ()
L4_ASSERTIONS = (
    "V1: 若 SKILL.md 同行提到默认和 .mkv，则 SKILL.md 必须有 -o 输出模板示例（含 %(）。",
    "V2: 若 SKILL.md 提到 .part.chunks，则 references/ 的活动 .md 或 APPENDIX.md 必须含 .part.chunks。",
)
# 第三方依赖文档不属本技能真相；仅排除根目录 venv/，不扩大 models/cache/history 豁免。
EXCLUDED_DIRS = ("venv",)
# L1 历史/迁移说明仅按同一行关键词豁免，不把过去/不存在的路径断言为现存。
L1_EXEMPT_CONTEXT = re.compile(r"旧路径|重排前|已迁移|已退休|不存在|历史")
# L1 围栏代码块中的字面路径多为目录树、%-模板或伪代码；行内反引号仍检查。
# 本仓真实可执行命令约定使用绝对路径，本就不受 L1 相对路径约束。
BACKUP_PREFIXES = ("backups", "pre-restructure-", "v2-archive-", "concert-residue-")
EXEMPT_CONTEXT = re.compile(r"退休|废弃|归档|history|历史", re.I)
LINK = re.compile(r'\]\(([^\s)]+)(?:\s+[\"\'][^\n]*?[\"\'])?\)', re.I)
LITERAL = re.compile(r'(?<![\w/\\])(?:scripts[/\\]|tests[/\\]|models[/\\]|(?:run|align|install)\.bat)[^\s`\"\'|]*')
RULES = ("L1", "L2", "L3", "L4", "L5", "L6", "L7")


def historical(path):
    return bool(path.parts and path.parts[0].lower() == "history")


def backup_archive(path):
    return any(part.lower().startswith(BACKUP_PREFIXES) for part in path.parts[:-1]) or any(
        name.lower().endswith((".bak-", ".bak")) for name in (path.name, path.stem))


def markdown(root):
    documents = []
    for directory, dirs, files in os.walk(root):
        if Path(directory) == root:
            dirs[:] = [name for name in dirs if name.lower() not in EXCLUDED_DIRS]
        documents.extend(Path(directory) / name for name in files if Path(name).suffix.lower() == ".md")
    return sorted(documents, key=lambda p: p.relative_to(root).as_posix())


def clean_target(raw):
    if any(marker in raw for marker in ("<", ">", "*", "%(")):
        return None
    value = unquote(raw).replace("\\", "/").rstrip(".,;:!?，。；：！？)]}→")
    if any(marker in value for marker in ("<", ">", "*", "%(")):
        return None
    if urlsplit(value).scheme or value.startswith(("//", "#", "/")):
        return None
    value = value.split("#", 1)[0].split("?", 1)[0]
    return re.sub(r":\d+(?:-\d+)?$", "", value) or None


def references(text, context_skipped=None):
    fence = None
    for number, line in enumerate(text.splitlines(), 1):
        marker = re.match(r"^\s*(`{3,}|~{3,})", line)
        if marker:
            token = marker.group(1)
            if fence is None:
                fence = token
            elif token[0] == fence[0] and len(token) >= len(fence) and not line[marker.end():].strip():
                fence = None
            continue
        candidates = [(match.group(1), "link") for match in LINK.finditer(line)]
        regions = [line] if fence else re.findall(r"`+([^`]+)`+", line)
        candidates.extend((match.group(), "repo") for region in regions for match in LITERAL.finditer(region))
        for raw, kind in candidates:
            target = clean_target(raw)
            if not target:
                continue
            reason = ("历史/迁移说明行" if L1_EXEMPT_CONTEXT.search(line) else
                      "围栏代码块字面路径" if fence and fence[0] == "`" and kind == "repo" else None)
            if reason:
                if context_skipped is not None:
                    context_skipped.append(dict(line=number, target=target, kind=kind,
                                                message=f"语境豁免跳过（{reason}）: {target}"))
                continue
            yield number, target, kind


def resolve_within_root(root, base, target):
    path = (base / target).resolve()
    return path if path.is_relative_to(root.resolve()) else None


def resolve_link(root, document, target):
    return resolve_within_root(root, document.parent, target)


def resolve_repo_path(root, target):
    return resolve_within_root(root, root, target)



# L5 本轮审计 83 条缺陷里 31 条是「过时」，几乎全部来自写死源码行号后漂移；
# 日志摘录属证据，不该一起禁，所以围栏代码块不查。
# L7 仅静态解析字面量；动态参数/文案与无法判定所属解析器的 usage 不猜测。
LINE_REFERENCE = re.compile(r"\.(?:py|bat|json|md|ps1)\s*:\s*\d+|文件\s*:\s*\d+", re.I)
L5_MIGRATION = re.compile(r"history|归档|墓碑|已废弃", re.I)
FLAGS = re.compile(r"(?<![\w-])--[A-Za-z0-9][A-Za-z0-9_-]*")


def new_files(root, suffixes, python=False):
    start = root / "scripts" if python else root
    found = []
    for directory, dirs, files in os.walk(start):
        dirs[:] = [d for d in dirs if d.lower() not in
                   ({"venv", "__pycache__", "tests"} if python else {"venv", "history"})]
        found.extend(Path(directory) / f for f in files if Path(f).suffix.lower() in suffixes)
    return sorted(found, key=lambda p: p.relative_to(root).as_posix())


def narrative_references(text):
    fence = None
    for number, line in enumerate(text.splitlines(), 1):
        marker = re.match(r"^\s*(`{3,}|~{3,})", line)
        if marker:
            token = marker.group(1)
            if fence is None:
                fence = token
            elif token[0] == fence[0] and len(token) >= len(fence) and not line[marker.end():].strip():
                fence = None
            continue
        if fence or L5_MIGRATION.search(line) or L1_EXEMPT_CONTEXT.search(line):
            continue
        for match in LINE_REFERENCE.finditer(line):
            yield number, match.group()


def python_usage(text, filename=None, exemptions=None):
    tree = ast.parse(text)
    parents = {child: node for node in ast.walk(tree) for child in ast.iter_child_nodes(node)}

    def scope(node):
        while node in parents:
            node = parents[node]
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                return node
        return tree

    def literal(node):
        return node.value if isinstance(node, ast.Constant) and isinstance(node.value, str) else None

    def method(node, name):
        return isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == name

    # Track only statically constructed argparse parsers and their argument groups.
    modules = {a.asname or a.name for n in tree.body if isinstance(n, ast.Import)
               for a in n.names if a.name == "argparse"}
    constructors = {a.asname or a.name for n in tree.body if isinstance(n, ast.ImportFrom)
                    and n.module == "argparse" for a in n.names if a.name == "ArgumentParser"}
    owners, parser_nodes, namespaces = {}, {}, {}
    assignments = sorted((n for n in ast.walk(tree) if isinstance(n, ast.Assign)), key=lambda n: n.lineno)
    for node in assignments:
        call = node.value
        if not isinstance(call, ast.Call):
            continue
        func = call.func
        constructor = ((isinstance(func, ast.Attribute) and func.attr == "ArgumentParser"
                        and isinstance(func.value, ast.Name) and func.value.id in modules)
                       or isinstance(func, ast.Name) and func.id in constructors)
        receiver = func.value.id if isinstance(func, ast.Attribute) and isinstance(func.value, ast.Name) else None
        key = (scope(node), receiver)
        for target in node.targets:
            if not isinstance(target, ast.Name):
                continue
            if constructor:
                owner = (scope(node), target.id)
                owners[owner] = owner
                parser_nodes[owner] = call
            elif isinstance(func, ast.Attribute) and key in owners:
                if func.attr in {"add_argument_group", "add_mutually_exclusive_group"}:
                    owners[(scope(node), target.id)] = owners[key]
                elif func.attr in {"parse_args", "parse_known_args"}:
                    namespaces[(scope(node), target.id)] = owners[key]
    arguments, allowed = [], {owner: set() for owner in parser_nodes}
    for owner, call in parser_nodes.items():
        if not any(k.arg == "add_help" and isinstance(k.value, ast.Constant) and k.value.value is False
                   for k in call.keywords):
            allowed[owner].add("--help")
    for node in sorted(ast.walk(tree), key=lambda n: getattr(n, "lineno", 0)):
        if not method(node, "add_argument") or not isinstance(node.func.value, ast.Name):
            continue
        owner = owners.get((scope(node), node.func.value.id))
        if owner is None:
            continue
        flags = [literal(a) for a in node.args if literal(a) is not None]
        allowed[owner].update(f for f in flags if f.startswith("--"))
        help_node = next((k.value for k in node.keywords if k.arg == "help"), None)
        help_text = literal(help_node)
        if help_text is not None:
            dest = next((literal(k.value) for k in node.keywords if k.arg == "dest"), None)
            dest = dest or next((f[2:].replace("-", "_") for f in flags if f.startswith("--")), None)
            arguments.append((node, owner, help_node, help_text, dest, flags))

    all_defined = set().union(*allowed.values()) if allowed else set()
    script_ref = re.compile(r"[\w./\\:-]+\.(?:py|bat)\b", re.I)
    own_name = (filename or "").replace("\\", "/").rsplit("/", 1)[-1].lower()
    has_downloader = any(literal(n) and "download.py" in literal(n).lower()
                         for n in ast.walk(tree) if isinstance(n, ast.Constant))
    invocation = re.compile(
        r"^(?:&\s|(?:python(?:[0-9.]+)?(?:\.exe)?|"
        r"[\w./\\:-]*venv[/\\]Scripts[/\\]python\.exe|"
        r"(?:\.[/\\])?(?:run|align)\.bat)(?:\s|$))", re.I)

    def unknown(value, node, owner, examples=False):
        fence = None
        for offset, line in enumerate(value.splitlines()):
            marker = re.match(r"^\s*(`{3,}|~{3,})", line)
            if marker:
                token = marker.group(1)
                if fence is None:
                    fence = token
                elif token[0] == fence[0] and len(token) >= len(fence):
                    fence = None
                continue
            external = any(ref.replace("\\", "/").rsplit("/", 1)[-1].lower() != own_name
                           for ref in script_ref.findall(line))
            # Role-only prose needs a concrete download.py literal in this AST too.
            downloader = has_downloader and bool(re.search(r"调(?:用)?下载器", line))
            command = (fence is not None or line.startswith(("    ", "\t"))) and invocation.match(line.strip())
            for flag in sorted(set(FLAGS.findall(line)) - allowed[owner]):
                # Ownership exemption, not a flag whitelist: only usage examples may
                # invoke another script. add_argument(help=...) remains strict; the
                # independent request/iteration check below is never bypassed.
                # 写明外部脚本名（external）就已证明归属，不要求该行必须是代码示例；
                # 只写角色（downloader）或调用前缀（command）证据较弱，仍限代码示例内。
                reason = ("跨脚本用法示例" if external else
                          "角色转交说明" if (examples and downloader) else
                          "代码块调用示例" if (examples and command) else None)
                if flag not in all_defined and reason:
                    if exemptions is not None:
                        exemptions.append(dict(line=node.lineno + offset, target=flag, kind="L7",
                                               message=f"L7 豁免（{reason}）: {flag}"))
                    continue
                yield node.lineno + offset, f"用户文案引用未声明旗标: {flag}"

    def tail_sleep(statements, owner, dest):
        if not statements:
            return False
        last = statements[-1]
        if isinstance(last, ast.Expr) and isinstance(last.value, ast.Call):
            call = last.value
            is_sleep = ((isinstance(call.func, ast.Attribute) and call.func.attr == "sleep")
                        or isinstance(call.func, ast.Name) and call.func.id == "sleep")
            return is_sleep and any(isinstance(n, ast.Attribute) and n.attr == dest
                                    and isinstance(n.value, ast.Name)
                                    and namespaces.get((scope(n), n.value.id)) == owner
                                    for arg in call.args for n in ast.walk(arg))
        if isinstance(last, (ast.Try, ast.TryStar)):
            return tail_sleep(last.finalbody, owner, dest)
        if isinstance(last, ast.If):
            return tail_sleep(last.body, owner, dest) or tail_sleep(last.orelse, owner, dest)
        return False

    for node, owner, help_node, help_text, dest, flags in arguments:
        yield from unknown(help_text, help_node, owner)
        if (dest and re.search(r"每(?:次|个)请求", help_text)
                and re.search(r"延迟|间隔|delay|sleep", help_text + " " + " ".join(flags), re.I)
                and any(isinstance(loop, (ast.For, ast.AsyncFor)) and scope(loop) is scope(node)
                        and tail_sleep(loop.body, owner, dest) for loop in ast.walk(tree))):
            yield help_node.lineno, "帮助文案可能描述的是每次请求，实现是每次迭代"
    # Only a single-parser entry point has unambiguous module-wide ownership.
    entry = any(isinstance(n, ast.If) and isinstance(n.test, ast.Compare)
                and isinstance(n.test.left, ast.Name) and n.test.left.id == "__name__"
                and any(isinstance(c, ast.Constant) and c.value == "__main__" for c in n.test.comparators)
                for n in tree.body)
    if len(parser_nodes) == 1 and entry:
        owner = next(iter(parser_nodes))
        doc = ast.get_docstring(tree, clean=False)
        if doc:
            for offset, line in enumerate(doc.splitlines()):
                # Explicitly delegated CLI prose has no provable local parser ownership.
                # 宽豁免仅保留给未传 exemptions 的 legacy 调用；主路径改用 unknown()
                # 里的精确判据（外部脚本引用 / 调用前缀 / 围栏），并在 -v 里逐条记录。
                if exemptions is None and re.search(
                        r"(?:调(?:用)?|传给|传递给|转交).{0,24}(?:的|CLI|命令)", line):
                    continue
                for number, message in unknown(line, tree.body[0].value, owner):
                    yield number + offset, message
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            name = node.func.id if isinstance(node.func, ast.Name) else node.func.attr if isinstance(node.func, ast.Attribute) else ""
            if name not in {"print", "echo"}:
                continue
            for arg in node.args:
                for item in ast.walk(arg):
                    value = literal(item)
                    if value:
                        for offset, line in enumerate(value.splitlines()):
                            if "--" in line and re.search(r"[\u4e00-\u9fff]", line):
                                for number, message in unknown(line, item, owner):
                                    yield number + offset, message


def lint_new(root, report, note=None):
    for path in new_files(root, {".md", ".bat"}):
        name = path.relative_to(root).as_posix()
        try:
            text = path.read_text(encoding="utf-8-sig")
        except (OSError, UnicodeError) as exc:
            report("L5", name, 1, f"无法读取 UTF-8 文案: {exc}")
            continue
        for number, fragment in narrative_references(text):
            report("L5", name, number, f"叙述性行号引用: {fragment}")
    for path in new_files(root, {".py"}, python=True):
        name = path.relative_to(root).as_posix()
        try:
            exemptions = []
            findings = list(python_usage(path.read_text(encoding="utf-8-sig"),
                                         filename=name, exemptions=exemptions))
        except (OSError, UnicodeError, SyntaxError) as exc:
            report("L7", name, getattr(exc, "lineno", None) or 1, f"无法静态解析用户文案: {exc}")
            continue
        if note is not None:
            for item in exemptions:
                note(item)
        for number, message in sorted(set(findings)):
            report("L7", name, number, message)



# This skill has no configured argparse entry; L6 is intentionally a no-op.
L6_ENTRIES = ()
L6_SENTINEL = re.compile(r"^<!-- (BEGIN|END) GENERATED PARAMS: (.+?) -->$")


def l6_constants(tree):
    values = {}
    for node in tree.body:
        if isinstance(node, ast.Assign):
            targets, value = node.targets, node.value
        elif isinstance(node, ast.AnnAssign):
            targets, value = [node.target], node.value
        else:
            continue
        for target in targets:
            if isinstance(target, ast.Name):
                values.setdefault(target.id, []).append(value)
    return {name: items[0] for name, items in values.items() if len(items) == 1}


def l6_default(node, constants, shadowed=()):
    def resolve(value, seen):
        if isinstance(value, ast.Name):
            if value.id in seen or value.id in shadowed or value.id not in constants:
                raise ValueError("not a unique module literal constant")
            return resolve(constants[value.id], seen | {value.id})
        return ast.literal_eval(value)

    if node is None:
        return "（未显式声明）", "（未显式声明；未推断 action 默认值）"
    expression = ast.unparse(node)
    try:
        return expression, repr(resolve(node, set()))
    except (ValueError, TypeError, SyntaxError, RecursionError):
        return expression, "（未解析表达式）"


def l6_arguments(text):
    tree = ast.parse(text)
    constants = l6_constants(tree)
    parents = {child: node for node in ast.walk(tree) for child in ast.iter_child_nodes(node)}

    def scope(node):
        while node in parents:
            node = parents[node]
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                return node
        return tree

    modules = {a.asname or a.name for n in tree.body if isinstance(n, ast.Import)
               for a in n.names if a.name == "argparse"}
    constructors = {a.asname or a.name for n in tree.body if isinstance(n, ast.ImportFrom)
                    and n.module == "argparse" for a in n.names if a.name == "ArgumentParser"}
    owners = set()
    for node in sorted(ast.walk(tree), key=lambda n: getattr(n, "lineno", 0)):
        if not isinstance(node, ast.Assign) or not isinstance(node.value, ast.Call):
            continue
        func = node.value.func
        constructor = ((isinstance(func, ast.Attribute) and func.attr == "ArgumentParser"
                        and isinstance(func.value, ast.Name) and func.value.id in modules)
                       or isinstance(func, ast.Name) and func.id in constructors)
        group = (isinstance(func, ast.Attribute) and isinstance(func.value, ast.Name)
                 and (scope(node), func.value.id) in owners
                 and func.attr in {"add_argument_group", "add_mutually_exclusive_group"})
        if constructor or group:
            owners.update((scope(node), target.id) for target in node.targets if isinstance(target, ast.Name))
    rows = []
    for node in ast.walk(tree):
        if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                and node.func.attr == "add_argument" and isinstance(node.func.value, ast.Name)
                and (scope(node), node.func.value.id) in owners):
            continue
        flags = [arg.value for arg in node.args if isinstance(arg, ast.Constant) and isinstance(arg.value, str)]
        if not flags:
            continue
        keywords = {item.arg: item.value for item in node.keywords}
        owner = scope(node)
        shadowed = {n.id for n in ast.walk(owner) if isinstance(n, ast.Name)
                    and isinstance(n.ctx, ast.Store) and scope(n) is owner} if owner is not tree else set()
        if isinstance(owner, (ast.FunctionDef, ast.AsyncFunctionDef)):
            shadowed.update(n.arg for n in ast.walk(owner.args) if isinstance(n, ast.arg))
        expression, value = l6_default(keywords.get("default"), constants, shadowed)
        help_node = keywords.get("help")
        help_text = (help_node.value if isinstance(help_node, ast.Constant) and isinstance(help_node.value, str)
                     else ast.unparse(help_node) if help_node is not None else "")
        rows.append((", ".join(sorted(flags)), expression, value, help_text))
    return sorted(rows)


def l6_cell(value):
    return value.replace("&", "&amp;").replace("|", "&#124;").replace("<", "&lt;").replace(">", "&gt;").replace("`", "&#96;").replace("\r", "&#13;").replace("\n", "<br>")


def l6_tables(root, report=None):
    tables = {}
    for relative, document in L6_ENTRIES:
        path = root / relative
        try:
            rows = l6_arguments(path.read_text(encoding="utf-8-sig"))
            if not rows:
                raise ValueError("未提取到任何静态 argparse 参数")
        except (OSError, UnicodeError, SyntaxError, ValueError, RecursionError) as exc:
            message = f"配置入口 {relative} 静态提取失败：{type(exc).__name__}: {exc}"
            if report is None:
                raise ValueError(message) from exc
            report("L6", document, 1, message)
            continue
        tables[path.name] = "| 旗标名 | 默认值表达式 | 静态确定值 | help 摘要 |\n|---|---|---|---|\n" + "".join(
            "| " + " | ".join(l6_cell(value) for value in row) + " |\n" for row in rows)
    return tables


def l6_blocks(tables):
    return "\n".join(f"<!-- BEGIN GENERATED PARAMS: {entry} -->\n{table}<!-- END GENERATED PARAMS: {entry} -->\n"
                     for entry, table in tables.items())


def l6_difference(actual, expected):
    a, b = actual.splitlines(keepends=True), expected.splitlines(keepends=True)
    for index in range(max(len(a), len(b))):
        left = a[index] if index < len(a) else "<EOF>"
        right = b[index] if index < len(b) else "<EOF>"
        if left != right:
            return index, f"块内第 {index + 1} 行，实际 {left[:100]!r}；应为 {right[:100]!r}"
    return 0, "内容不同"


def lint_l6(root, report):
    if not L6_ENTRIES:
        return
    # Generic old-rule fixtures without any configured source/document have no L6 contract.
    if not any((root / relative).exists() or (root / document).exists()
               for relative, document in L6_ENTRIES):
        return
    configured = {Path(relative).name: document for relative, document in L6_ENTRIES}
    tables = l6_tables(root, report)
    counts = {entry: 0 for entry in configured}
    documents = set(configured.values())
    paths = set(markdown(root)) | {root / document for document in documents}
    for path in sorted(paths):
        name = path.relative_to(root).as_posix()
        if not path.is_file():
            report("L6", name, 1, "必需参数表文档缺失")
            continue
        with path.open(encoding="utf-8", newline="") as stream:
            text = stream.read()
        pending = None
        for number, line in enumerate(text.splitlines(keepends=True), 1):
            match = L6_SENTINEL.fullmatch(line.rstrip("\r\n"))
            if not match:
                if pending is not None:
                    pending[2].append(line)
                continue
            kind, entry = match.groups()
            if entry not in configured:
                report("L6", name, number, f"生成块结构错误：未知入口 {entry}")
            if kind == "BEGIN":
                if entry in configured:
                    if name != configured[entry]:
                        report("L6", name, number, f"入口 {entry} 生成块必须位于 {configured[entry]}")
                    else:
                        counts[entry] += 1
                if pending is not None:
                    report("L6", name, pending[1], f"生成块结构错误（入口 {pending[0]}）：缺少 END 哨兵")
                pending = [entry, number, []]
            elif pending is None or pending[0] != entry:
                report("L6", name, number, f"生成块结构错误（入口 {entry}）：END 无对应 BEGIN")
            else:
                if entry in tables:
                    actual = "".join(pending[2])
                    if actual != tables[entry]:
                        offset, summary = l6_difference(actual, tables[entry])
                        report("L6", name, pending[1] + 1 + offset,
                               f"参数表与 argparse 不一致（入口 {entry}）：{summary}")
                pending = None
        if pending is not None:
            report("L6", name, pending[1], f"生成块结构错误（入口 {pending[0]}）：缺少 END 哨兵")
    for entry, count in counts.items():
        if count != 1:
            report("L6", configured[entry], 1, f"必需生成块覆盖错误：入口 {entry} 应有且仅有一个块，实际 {count}")


def l6_self_test(copied, directory, check):
    fixture = directory / "l6-fixture"
    fixture.mkdir()
    if not L6_ENTRIES:
        check(l6_tables(fixture) == {}, "L6 空配置合法 no-op")
        return
    for relative, document in L6_ENTRIES:
        path = fixture / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("import argparse\nDEFAULT_DIR = 'base'\nALIAS = DEFAULT_DIR\np = argparse.ArgumentParser()\np.add_argument('--value', default=8)\np.add_argument('--dir', default=ALIAS)\n", encoding="utf-8")
    document = fixture / L6_ENTRIES[0][1]
    content = l6_blocks(l6_tables(fixture))
    document.write_text(content, encoding="utf-8", newline="")

    def result():
        issues = []
        lint_l6(fixture, lambda *args: issues.append(args))
        return issues

    check(not result(), "L6 正确三块绿")
    entry = Path(L6_ENTRIES[0][0]).name
    block = l6_blocks({entry: l6_tables(fixture)[entry]})
    for label, changed in (
            ("删除完整单块", content.replace(block, "")),
            ("删除所有块", ""),
            ("重复块", content + block),
            ("缺END", content.replace(f"<!-- END GENERATED PARAMS: {entry} -->", "")),
            ("未知入口", content + block.replace(entry, "unknown.py"))):
        document.write_text(changed, encoding="utf-8", newline="")
        check(bool(result()), "L6 " + label + "变红")
        document.write_text(content, encoding="utf-8", newline="")
        check(not result(), "L6 " + label + "恢复精确回基线")
    path = fixture / L6_ENTRIES[0][0]
    source = path.read_text(encoding="utf-8")
    for label, changed in (("显式默认值", source.replace("default=8", "default=9")),
                           ("静态常量值", source.replace("'base'", "'changed'"))):
        path.write_text(changed, encoding="utf-8")
        check(bool(result()), "L6 " + label + "变红")
        path.write_text(source, encoding="utf-8")
        check(not result(), "L6 " + label + "恢复精确回基线")


def lint(root):
    issues, scanned, texts, skipped, context_skipped = [], [], {}, [], []

    def report(rule, file, line, message):
        issues.append(dict(rule=rule, file=file, line=line, message=message))

    for path in markdown(root):
        rel = path.relative_to(root)
        name = rel.as_posix()
        scanned.append(name)
        try:
            text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeError) as exc:
            report("L2" if historical(rel) else "L1", name, 1, f"无法读取 UTF-8 文档: {exc}")
            continue
        texts[name] = text
        lines = text.splitlines()
        if historical(rel):
            if not backup_archive(rel) and not any("DEPRECATED:" in line for line in lines[:5]):
                report("L2", name, 1, "归档文档前 5 行缺少 DEPRECATED:")
            continue
        document_skips = []
        refs = sorted(set(references(text, document_skips)))
        context_skipped.extend(dict(file=name, **item) for item in document_skips)
        for number, target, kind in refs:
            resolved = (resolve_link(root, path, target) if kind == "link"
                        else resolve_repo_path(root, target))
            if resolved is None:
                skipped.append(dict(file=name, line=number, target=target, kind=kind,
                                    message=f"越界跳过: {target}"))
            elif not resolved.exists():
                report("L1", name, number, f"缺失路径: {target}")
        for number, line in enumerate(lines, 1):
            if EXEMPT_CONTEXT.search(line):
                continue
            normalized = line.replace("\\", "/")
            for term in L3_TERMS:
                if term in normalized:
                    report("L3", name, number, f"禁用肯定式表述: {term}")
            if ANDROID_REQUIRED and "player_client=android" in line:
                context = line if "必须" in line else "\n".join(lines[max(0, number - 5):number])
                if "必须" in context and not re.search(r"不必|无需|不需要|不要|禁止|并非必须|不是必须", context):
                    report("L3", name, number, "禁用肯定式表述: 必须使用 player_client=android")

    skill = texts.get("SKILL.md", "")
    skill_lines = skill.splitlines()

    def whitelist(index, trigger, passed):
        hits = [n for n, line in enumerate(skill_lines, 1) if trigger(line)]
        if hits and not passed:
            report("L4", "SKILL.md", hits[0], "白名单断言失败: " + L4_ASSERTIONS[index])

    if ANDROID_REQUIRED:
        asr = texts.get("scripts/asr/README.md", "")
        pipeline = texts.get("scripts/pipeline/README.md", "")
        whitelist(0, lambda line: bool(re.search(r"(?:60|2)\s*s", line)) and "滑窗" in line,
                  bool(re.search(r"(?<!\d)60(?!\d)", asr)) and bool(re.search(r"(?<!\d)2(?!\d)", asr)))
        whitelist(1, lambda line: "MIN_CUE_CHARS" in line, bool(re.search(r"(?<!\d)6(?!\d)", pipeline)))
    else:
        whitelist(0, lambda line: ".mkv" in line.lower() and "默认" in line,
                  bool(re.search(r"(?m)^\s*-o\s+[^\n]*%\(", skill)))
        detail = "\n".join(value for name, value in texts.items()
                           if name == "APPENDIX.md" or name.startswith("references/"))
        whitelist(1, lambda line: ".part.chunks" in line, ".part.chunks" in detail)
    lint_new(root, report, context_skipped.append)
    lint_l6(root, report)
    counts = {rule: sum(issue["rule"] == rule for issue in issues) for rule in RULES}
    return dict(root=str(root), ok=not issues, counts=counts, scanned=scanned, violations=issues, skipped=skipped, context_skipped=context_skipped)


def signature(result, rule):
    return {(v["file"], v["line"], v["message"]) for v in result["violations"] if v["rule"] == rule}


def self_test(root):
    events = []

    def check(condition, message):
        if not condition:
            raise AssertionError(message)
        events.append("PASS " + message)

    def copy_file(source, target):
        if Path(source).suffix.lower() == ".md":
            return shutil.copy2(source, target)
        try:
            os.link(source, target)
            return target
        except OSError:
            return shutil.copy2(source, target)

    with tempfile.TemporaryDirectory(prefix="dsh-doc-lint-") as directory:
        fixture = Path(directory) / "paths"
        (fixture / "references").mkdir(parents=True)
        (fixture / "scripts").mkdir()
        (fixture / "scripts" / "README.md").write_text("# scripts\n", encoding="utf-8")
        (fixture / "scripts" / "entry.py").write_text("", encoding="utf-8")
        (fixture / "target").write_text("", encoding="utf-8")
        document = fixture / "references" / "links.md"
        document.write_text(
            "[up](../scripts/README.md) [plain](../target)\n"
            "`scripts/entry.py`\n```text\nscripts/entry.py\n```\n"
            "[outside](../../outside) `scripts/../../outside`\n"
            "[template](../<name>.md) `scripts/%(name)s` `scripts/*.py`\n",
            encoding="utf-8")
        paths = lint(fixture)
        check(paths["ok"] and len(paths["skipped"]) == 2,
              "路径语义：链接按文档目录、字面路径按技能根、模板跳过、越界跳过")
        document.write_text("[missing](../missing)\n", encoding="utf-8")
        check(signature(lint(fixture), "L1") == {
            ("references/links.md", 1, "缺失路径: ../missing")},
            "无扩展名相对链接缺失会红")
        document.write_text(
            "历史：`scripts/missing-history.py` [old](../missing-history)\n"
            "```text\nscripts/missing-tree.py\n```\n"
            "`scripts/missing-inline.py`\n"
            "```text\n[missing](../missing-fenced-link)\n```\n", encoding="utf-8")
        contexts = lint(fixture)
        check(signature(contexts, "L1") == {
            ("references/links.md", 5, "缺失路径: scripts/missing-inline.py"),
            ("references/links.md", 7, "缺失路径: ../missing-fenced-link")},
            "语境豁免不屏蔽普通行内路径或围栏内 Markdown 链接死链")
        check({item["line"] for item in contexts["context_skipped"]} == {1, 3}
              and all("语境豁免跳过" in item["message"] for item in contexts["context_skipped"]),
              "历史/迁移行与围栏字面路径豁免均记录行号")
        (fixture / "venv").mkdir()
        (fixture / "venv" / "third-party.md").write_text("[missing](missing)\n", encoding="utf-8")
        check("venv/third-party.md" not in lint(fixture)["scanned"], "整目录排除第三方 venv 文档")
        copied = Path(directory) / "skill"
        # 只复制文档与入口脚本所需的小文件；不复制 venv/models/cache。
        # 既往 tempfile 子目录创建 WinError 5 的根因未证实，不修改权限。
        # history 也排除：L2 段落自带「无合格归档则造一个带墓碑样本」的兜底。
        shutil.copytree(root, copied, copy_function=copy_file, symlinks=True,
                        ignore=shutil.ignore_patterns(
                            "venv", "models", "cache", "__pycache__", ".git", "history"))
        baseline = lint(copied)
        events.append("baseline " + " ".join(f"{key}={value}" for key, value in baseline["counts"].items()))
        candidates = []
        for doc in markdown(copied):
            if historical(doc.relative_to(copied)):
                continue
            for number, target, kind in references(doc.read_text(encoding="utf-8")):
                path = (resolve_link(copied, doc, target) if kind == "link"
                        else resolve_repo_path(copied, target))
                if (path is not None and path.is_file() and not path.is_symlink() and path.stat().st_size < 1024 * 1024
                        and path.resolve().is_relative_to(copied.resolve()) and path.suffix.lower() != ".md"):
                    candidates.append((doc, number, target, path))
        check(bool(candidates), "找到真实文档引用的现存小文件")
        doc, number, target, path = candidates[0]
        content = path.read_bytes()
        # This is an inspected, resolved path inside the disposable copy only.
        path.unlink()
        broken = lint(copied)
        expected = (doc.relative_to(copied).as_posix(), number, f"缺失路径: {target}")
        check(expected in signature(broken, "L1") - signature(baseline, "L1"),
              f"L1 删除文件会红: {target}")
        path.write_bytes(content)
        check(signature(lint(copied), "L1") == signature(baseline, "L1"),
              "L1 补回文件回绿（新增违规=0，精确恢复基线）")
        archives = [p for p in markdown(copied) if historical(p.relative_to(copied))
                    and not backup_archive(p.relative_to(copied))
                    and any("DEPRECATED:" in line for line in p.read_text(encoding="utf-8").splitlines()[:5])]
        if archives:
            archive = archives[0]
        else:
            archive = copied / "history" / "doc-lint-self-test.md"
            archive.parent.mkdir(parents=True, exist_ok=True)
            archive.write_text("DEPRECATED: 自测归档样本\n# archive\n", encoding="utf-8")
            events.append("fixture: 临时副本无合格归档，添加带墓碑样本")
        before = lint(copied)
        content = archive.read_text(encoding="utf-8")
        archive.write_text("\n".join(line for line in content.splitlines() if "DEPRECATED:" not in line) + "\n", encoding="utf-8")
        new = signature(lint(copied), "L2") - signature(before, "L2")
        check(any(item[0] == archive.relative_to(copied).as_posix() for item in new),
              f"L2 删除墓碑会红: {archive.relative_to(copied).as_posix()}")
        archive.write_text(content, encoding="utf-8")
        check(signature(lint(copied), "L2") == signature(before, "L2"), "L2 恢复墓碑回绿（精确恢复基线）")

        # Only newly created files are changed; copied non-md files may share inodes.
        before_new = lint(copied)
        probe = copied / "doc-lint-l5-probe.bat"
        check(not probe.exists(), "L5 临时负对照路径未占用")
        probe.write_text("rem 参见 worker.py:123\n", encoding="utf-8")
        check(bool(signature(lint(copied), "L5") - signature(before_new, "L5")),
              "L5 叙述性行号引用负对照变红")
        probe.unlink()
        check(lint(copied) == before_new, "L5 恢复后精确回绿（完整结果恢复基线）")
        probe = copied / "scripts" / "doc_lint_l7_probe.py"
        check(not probe.exists(), "L7 临时负对照路径未占用")
        sample = ("import argparse\nimport time\ndef main():\n"
                  "    parser = argparse.ArgumentParser()\n"
                  "    parser.add_argument('--delay', help='每次请求延迟')\n"
                  "    args = parser.parse_args()\n"
                  "    for song in songs:\n"
                  "        try:\n            print(song)\n"
                  "        finally:\n            time.sleep(args.delay)\n")
        probe.write_text(sample, encoding="utf-8")
        check(any("每次迭代" in item[2] for item in
                  signature(lint(copied), "L7") - signature(before_new, "L7")),
              "L7 每次请求文案/每首歌后 sleep 负对照变红")
        probe.unlink()
        check(lint(copied) == before_new, "L7 恢复后精确回绿（完整结果恢复基线）")
        check(list(narrative_references("```text\na.py:1\n```\n~~~\n文件:2\n~~~\n归档 a.py:3\n")) == [],
              "L5 两类围栏与迁移行豁免")
        check(list(python_usage(sample.replace("每次请求延迟", "每首歌后延迟"))) == [],
              "L7 正确迭代文案不误报")
        wrong_flag = sample.replace("每次请求延迟", "使用 --missing 旗标")
        check(any("--missing" in message for _, message in python_usage(wrong_flag)),
              "L7 help 未声明旗标负对照变红")
        l6_self_test(copied, Path(directory), check)
    return dict(ok=True, self_test=events)


def main():
    parser = argparse.ArgumentParser(description=__doc__ or "技能文档一致性自检（Python 标准库）")
    parser.add_argument("--json", action="store_true", help="输出单个 JSON 对象；-v 详情包含于 scanned/skipped/context_skipped 字段")
    parser.add_argument("-v", "--verbose", action="store_true", help="列出扫描文件及规则计数")
    parser.add_argument("--self-test", action="store_true", help="在临时技能副本执行删除/恢复负对照")
    parser.add_argument("--emit-params", action="store_true", help="打印由 argparse 静态生成的全部参数块")
    args = parser.parse_args()
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    root = Path(__file__).resolve().parents[2]
    if args.emit_params:
        try:
            if hasattr(sys.stdout, "reconfigure"):
                sys.stdout.reconfigure(newline="")
            print(l6_blocks(l6_tables(root)), end="")
        except ValueError as exc:
            print(f"[L6] {exc}", file=sys.stderr)
            return 1
        return 0
    try:
        result = self_test(root) if args.self_test else lint(root)
    except (OSError, UnicodeError, AssertionError) as exc:
        result = dict(ok=False, error=str(exc))
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    elif "error" in result:
        print(f"{Path(__file__).name}:1: 自检失败: {result['error']}")
    elif args.self_test:
        print("\n".join(result["self_test"]))
        print("SELF-TEST PASS")
    else:
        if args.verbose:
            for name in result["scanned"]:
                print(f"SCAN {name}")
            for item in result["skipped"] + result["context_skipped"]:
                print(f"{item['file']}:{item['line']}: {item['message']}")
        for issue in result["violations"]:
            print(f"{issue['file']}:{issue['line']}: [{issue['rule']}] {issue['message']}")
        print("SUMMARY " + " ".join(f"{key}={value}" for key, value in result["counts"].items())
              + f" files={len(result['scanned'])} " + ("PASS" if result["ok"] else "FAIL"))
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
