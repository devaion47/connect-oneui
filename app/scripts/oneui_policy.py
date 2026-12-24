"""삼성 vendor에만 있는 SELinux 규칙 가운데 시스템 쪽 몫을 뽑는다. import_firmware.py가 기반 이미지를 만들 때 쓴다.

삼성은 자기 시스템 프로세스의 규칙 일부를 vendor 파티션(vendor_sepolicy.cil)에 둔다. 이 도구는 단말의 vendor를 그대로
쓰므로 그 규칙이 사라지고, enforcing에서 netd의 소켓처럼 부팅에 필요한 것까지 막힌다. 그래서 시스템 프로세스가
플랫폼 쪽(system, system_ext, product) 타입에 갖는 권한만 골라 system_ext 정책에 더한다.

vendor 정책은 플랫폼의 이름을 버전이 붙은 이름(system_server_202504)으로 부른다. 그 이름이 지금 어느 타입인지는 펌웨어의
대응 파일(mapping/<버전>.cil)을 따른다. 태블릿이 부팅할 때 하는 일과 같으므로, 거기에 없는 이름은 여기서도 비어 있다.
타입의 속성 소속도 함께 옮긴다. 빠뜨리면 권한이 사라질 뿐 아니라 "이 속성에 든 것만 빼고"라는 규칙이 더 넓어진다.
vendor 데몬의 규칙은 옮기지 않고, 주체가 속성이나 묶음이면 그 가운데 시스템 프로세스에만 준다.
"""
from collections import defaultdict
from dataclasses import dataclass
from functools import reduce
from itertools import product
import re

TOKEN = re.compile(r';[^\n]*|"[^"]*"|\(|\)|[^\s()";]+')
OPERATORS = {"and", "or", "not", "xor", "all", "eq", "neq", "dom", "domby", "incomp", "range"}
DECLARATIONS = ("type", "typeattribute", "typealias")
RULES = ("allow", "dontaudit", "allowx", "typetransition")
# vendor가 라벨을 정하지만 만들고 쓰는 쪽은 시스템인 경로. /data/vendor와 /mnt/vendor는 뺀다
SYSTEM_PATHS = re.compile(
    r"/(data(?!/vendor)|dev/socket|metadata|cache|mnt(?!/vendor)|efs|system|system_ext|product)\b")


@dataclass
class Platform:
    """플랫폼 쪽 파일의 내용. 파티션 순서는 system, system_ext, product다."""
    policies: list
    file_contexts: list
    mappings: list  # vendor 정책과 같은 버전의 mapping/<버전>.cil


@dataclass
class Vendor:
    policy: str
    file_contexts: str
    version: str  # plat_sepolicy_vers.txt
    passwd: str


@dataclass
class Additions:
    policy: str
    file_contexts: str
    seapp_contexts: str


def statements(text):
    """CIL의 최상위 문장들을 중첩 목록으로."""
    out, stack, current = [], [], None
    for match in TOKEN.finditer(text):
        token = match.group(0)
        if token[0] == ";":
            continue
        if token == "(":
            new = []
            if current is not None:
                current.append(new)
            stack.append(current)
            current = new
        elif current is None:  # 괄호 밖의 글자나 짝이 없는 ")"
            raise ValueError("CIL")
        elif token == ")":
            done, current = current, stack.pop()
            if current is None:
                out.append(done)
        else:
            current.append(token)
    if stack or current is not None:
        raise ValueError("CIL")
    return out


def names(expression):
    if isinstance(expression, str):
        if expression not in OPERATORS:
            yield expression
    else:
        for part in expression:
            yield from names(part)


def text(expression):
    return expression if isinstance(expression, str) else "(" + " ".join(map(text, expression)) + ")"


def context_rows(contexts):
    """file_contexts의 (경로 정규식, 타입, 줄)."""
    for line in contexts.splitlines():
        fields = line.split()
        if len(fields) > 1 and not fields[0].startswith("#") and fields[-1].count(":") >= 3:
            yield fields[0], fields[-1].split(":")[2], line.rstrip()


def listed(statement):
    """typeattributeset 문장에 그대로 나열된 이름. and, not 같은 식이면 빈 목록."""
    value = [statement[2]] if isinstance(statement[2], str) else statement[2]
    return value if all(isinstance(name, str) and name not in OPERATORS for name in value) else []


def union(expressions):
    """빈 묶음(None)을 뺀 식들의 합집합."""
    return reduce(lambda a, b: ["or", a, b] if a else b, filter(None, expressions), None)


class Extractor:
    def __init__(self, platform, vendor):
        self.suffix = "_" + vendor.version.split()[0].replace(".", "_")
        self.theirs = statements(vendor.policy)
        ours = [s for policy in platform.policies for s in statements(policy) if s]
        self.platform_names = {s[1] for s in ours if s[0] in DECLARATIONS}
        self.platform_attributes = {s[1] for s in ours if s[0] == "typeattribute"}
        self.known_rules = {text(s) for s in ours if s[0] in RULES}
        self.adopted, self.context_lines = self._adopt(platform, vendor)
        self.platform_names |= self.adopted
        self.mapping = defaultdict(list)  # 버전이 붙은 이름 -> 지금의 타입들
        for s in (s for mapping in platform.mappings for s in statements(mapping)):
            if s[0] == "typeattributeset":
                self.mapping[s[1]] += [name for name in listed(s) if name in self.platform_names]
        unknown = {s[1] for s in self.theirs if s[0] == "typeattribute"} - self.platform_names
        self.sets = defaultdict(list)  # vendor만 아는 속성과 이름 없는 묶음 -> 식들
        for s in self.theirs:
            if s[0] == "typeattributeset" and s[1] in unknown:
                self.sets[s[1]].append(s[2])
        self.helpers = {}  # 새 이름으로 다시 만든 묶음 -> 식. 비었으면 None
        self.members = defaultdict(set)  # 플랫폼의 속성 -> 플랫폼 정책이 이미 넣은 타입
        for s in ours:
            if s[0] == "typeattributeset":
                self.members[s[1]].update(listed(s))
        self.domains, self.core = (
            {kind for s in [*ours, *self.theirs] if s[0] == "typeattributeset" and s[1] == attribute
             for name in listed(s) for kind in self.resolve(name)} for attribute in ("domain", "coredomain"))

    def _adopt(self, platform, vendor):
        """vendor만 선언하지만 시스템이 만드는 소켓·폴더에 붙는 타입과, 그 file_contexts 줄."""
        declared = {s[1] for s in self.theirs if s[0] == "type"} - self.platform_names
        labelled = {row.split()[0] for contexts in platform.file_contexts for row in contexts.splitlines()
                    if row.strip() and not row.strip().startswith("#")}
        adopted, lines = set(), []
        for path, kind, line in context_rows(vendor.file_contexts):
            if not SYSTEM_PATHS.match(path) or path in labelled:
                continue
            if kind in declared:
                adopted.add(kind)
            elif kind not in self.platform_names:
                continue
            lines.append(line)
        return adopted, lines

    def resolve(self, name):
        """vendor 정책의 이름이 새 정책에서 가리키는 이름들. 단말에 없는 것이면 빈 목록."""
        if name in self.sets:
            new = "sv_" + name.removesuffix(self.suffix)
            if new not in self.helpers:
                self.helpers[new] = union(map(self.renamed, self.sets[name]))
            return [new] if self.helpers[new] else []
        if name.endswith(self.suffix):
            return list(dict.fromkeys(self.mapping[name]))
        return [name] if name == "self" or name in self.platform_names else []

    def renamed(self, value):
        """식에 든 이름을 새 이름으로 바꾼다. 남는 타입이 없으면 None."""
        if isinstance(value, str) or value[0] not in OPERATORS:
            return [new for name in names(value) for new in self.resolve(name)] or None
        operator, *parts = value
        parts = [self.renamed(part) for part in parts]
        if operator == "all" or (operator == "not" and not parts[0]):
            return ["all"]
        if operator == "or":
            return union(parts)
        if operator not in ("and", "not"):
            raise ValueError("CIL")
        return [operator, *parts] if all(parts) else None

    def subjects(self, name, target_class):
        """규칙의 주체들. 이름이 같은 단말의 데몬이 권한을 얻지 않게, 프로세스면 시스템 프로세스만 남긴다."""
        out = self.resolve(name)
        if target_class == "filesystem":  # 이 클래스의 주체는 프로세스가 아니라 파일의 타입이다
            return out
        for i, kind in enumerate(out):
            if kind in self.platform_attributes or kind in self.helpers:
                out[i] = "sv_core_" + kind.removeprefix("sv_")
                self.helpers[out[i]] = ["and", [kind], ["coredomain"]]
        return [kind for kind in out if self.ours(kind)]

    def ours(self, kind):
        return kind in self.core or kind not in self.domains

    def rules(self):
        """옮길 규칙의 글을 vendor 정책의 순서로."""
        for s in self.theirs:
            if s[0] == "typetransition":  # (typetransition 주체 대상 클래스 ["이름"] 결과)
                target_class, tails = s[3], [[*s[3:-1], result] for result in self.resolve(s[-1])]
            elif s[0] in RULES:
                target_class, tails = s[3][0], [s[3:]]
            else:
                continue
            for subject, target, tail in product(self.subjects(s[1], target_class), self.resolve(s[2]), tails):
                rule = text([s[0], subject, target, *tail])
                if rule not in self.known_rules:
                    yield rule

    def policy(self):
        rules = list(dict.fromkeys(self.rules()))
        memberships = defaultdict(dict)  # 플랫폼의 속성 -> 새로 넣을 타입(순서를 지키려고 dict를 쓴다)
        for s in self.theirs:
            if s[0] == "typeattributeset" and s[1] in self.platform_attributes:
                memberships[s[1]] |= {kind: None for name in listed(s) for kind in self.resolve(name)
                                      if kind not in self.members[s[1]] and self.ours(kind)}
        used = {name for rule in rules for name in rule.split()[1:3]}
        while more := {name for new in used & self.helpers.keys() for name in names(self.helpers[new])} - used:
            used |= more
        lines = [f"; system-side rules copied from this firmware's own vendor_sepolicy.cil (suffix {self.suffix} removed)"]
        for kind in sorted(self.adopted):
            lines += [f"(type {kind})", f"(roletype object_r {kind})"]
        lines += [f"(typeattributeset {attribute} ({' '.join(kinds)}))" for attribute, kinds in sorted(memberships.items()) if kinds]
        for new in sorted(used & self.helpers.keys()):
            lines += [f"(typeattribute {new})", f"(typeattributeset {new} {text(self.helpers[new])})"]
        return "\n".join(lines + rules) + "\n"


def seapp_additions(seapp_contexts, passwd):
    """seapp_contexts의 user=vendor_<이름> 줄을 user=oem_<uid>로도 쓴다. 그 이름은 삼성 /vendor/etc/passwd에만 있다."""
    uids = {row.split(":")[0]: row.split(":")[2] for row in passwd.splitlines() if row.count(":") > 3}
    out = []
    for line in seapp_contexts.splitlines():
        match = re.match(r"\s*user=(vendor_\w+)\b(.*)", line)
        if match and match.group(1) in uids:
            out.append(f"user=oem_{uids[match.group(1)]}{match.group(2).rstrip()}")
    return "\n".join(out) + "\n"


def additions(platform, vendor, seapp_contexts):
    """system_ext의 세 파일에 더할 내용."""
    extractor = Extractor(platform, vendor)
    return Additions(extractor.policy(), "\n".join(extractor.context_lines) + "\n",
                     seapp_additions(seapp_contexts, vendor.passwd))
