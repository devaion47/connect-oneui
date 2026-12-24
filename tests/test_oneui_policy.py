"""app/scripts/oneui_policy.py의 호스트 테스트. 지어낸 찻집 정책으로 vendor 정책에서 시스템 쪽 몫만 옮겨지는지 본다.

SYSTEM·SYSTEM_EXT·PRODUCT가 플랫폼 쪽 정책이고 VENDOR는 그 위에서 도는 vendor 정책이다. vendor의 버전이 34.0이라
플랫폼의 타입을 뒤에 _34_0을 붙여 부르고, 그 이름이 지금 어느 타입인지는 MAPPING이 정한다. brewer와 server는 시스템
프로세스, kettled는 플랫폼도 이름을 아는 vendor 데몬, cooler는 vendor만 아는 데몬이다. 여기 나오는 정책은 옮긴 결과까지
secilc로 컴파일되는 것을 확인했다.
"""
import os
import subprocess
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app" / "scripts"))
from oneui_policy import Platform, Vendor, additions, statements  # noqa: E402

SYSTEM = """\
(typeattribute domain)
(typeattribute coredomain)
(typeattribute file_type)
(typeattribute shared_type)
(typeattribute guest)
(type brewer)
(type server)
(type kettled)
(type tea_file)
(type card_file)
(type cup_file)
(type mug_file)
(typeattributeset domain (brewer server kettled))
(typeattributeset coredomain (brewer server))
(typeattributeset file_type (tea_file menu_file shop_dir card_file cup_file mug_file))
; 번호가 같은 vendor의 묶음과는 상관없는 묶음이다
(typeattribute base_typeattr_1)
(typeattributeset base_typeattr_1 (and (file_type) (not (tea_file))))
(allow brewer base_typeattr_1 (file (getattr)))
(allow brewer tea_file (file (read)))
"""
SYSTEM_EXT = "(type menu_file)\n"
PRODUCT = "(type shop_dir)\n"
# cup_file은 판이 바뀌며 두 타입으로 나뉘었고, old_file은 없어졌고, card_file은 대응에서 빠졌다
MAPPING = "(type old_file)\n(typeattributeset old_file_34_0 (old_file))\n" + "".join(
    f"(expandtypeattribute ({name}_34_0) true)\n(typeattributeset {name}_34_0 ({name}))\n"
    for name in ("brewer", "server", "kettled", "tea_file", "cup_file"))
MAPPING_EXT = ("(typeattributeset menu_file_34_0 (menu_file))\n(typeattributeset cup_file_34_0 (mug_file cup_file))\n"
               "(typeattributeset tea_file_34_0 (tea_file))\n")  # 같은 대응이 두 파일에 있기도 하다
MAPPING_PRODUCT = "(typeattributeset shop_dir_34_0 (shop_dir))\n"
VENDOR = """\
(type cooler)
(type ice_file)
(type order_socket)
(type stock_data_file)
(typeattribute cold_type)
(typeattributeset domain (cooler))
(typeattributeset cold_type (ice_file stock_data_file))
(typeattributeset shared_type (ice_file order_socket))
(typeattributeset file_type (ice_file stock_data_file order_socket))
(typeattribute base_typeattr_1_34_0)
(typeattributeset base_typeattr_1_34_0 (and (domain) (not (kettled_34_0))))
(typeattribute base_typeattr_2_34_0)
(typeattributeset base_typeattr_2_34_0 (and (domain) (not (cooler))))
(typeattribute base_typeattr_3_34_0)
(typeattributeset base_typeattr_3_34_0 (and (cooler) (not (kettled_34_0))))
(typeattribute base_typeattr_4_34_0)
(typeattributeset base_typeattr_4_34_0 (and (domain) (not (base_typeattr_1_34_0 cooler))))
(typeattribute base_typeattr_10_34_0)
(typeattributeset base_typeattr_10_34_0 (and (all) (not (tea_file_34_0 menu_file_34_0))))
"""
PLATFORM_LABELS = "# 주석\n\n/data/menu(/.*)?    u:object_r:menu_file:s0\n"
SYSTEM_LABELS = """\
/data/stock(/.*)?           u:object_r:stock_data_file:s0
/dev/socket/order      -s   u:object_r:order_socket:s0
"""
VENDOR_LABELS = SYSTEM_LABELS + "/vendor/bin/cooler     --   u:object_r:ice_file:s0\n"
PASSWD = "vendor_brew:x:5010:5011::/:/bin/sh\nvendor_ice:x:5020:5020::/:/bin/sh\n"

RULES = """\
(allow brewer_34_0 menu_file_34_0 (file (read open)))
(typetransition brewer_34_0 shop_dir_34_0 sock_file "order; (main)" order_socket)
(allow brewer_34_0 base_typeattr_1_34_0 (file (getattr)))
(allow base_typeattr_1_34_0 base_typeattr_10_34_0 (file (getattr)))
(allow brewer_34_0 menu_file_34_0 (file (read open)))
(dontaudit brewer_34_0 kettled_34_0 (process (signal)))
"""
ADDED_POLICY = """\
; system-side rules copied from this firmware's own vendor_sepolicy.cil (suffix _34_0 removed)
(type order_socket)
(roletype object_r order_socket)
(type stock_data_file)
(roletype object_r stock_data_file)
(typeattributeset file_type (stock_data_file order_socket))
(typeattributeset shared_type (order_socket))
(typeattribute sv_base_typeattr_1)
(typeattributeset sv_base_typeattr_1 (and (domain) (not (kettled))))
(typeattribute sv_base_typeattr_10)
(typeattributeset sv_base_typeattr_10 (and (all) (not (tea_file menu_file))))
(typeattribute sv_core_base_typeattr_1)
(typeattributeset sv_core_base_typeattr_1 (and (sv_base_typeattr_1) (coredomain)))
(allow brewer menu_file (file (read open)))
(typetransition brewer shop_dir sock_file "order; (main)" order_socket)
(allow brewer sv_base_typeattr_1 (file (getattr)))
(allow sv_core_base_typeattr_1 sv_base_typeattr_10 (file (getattr)))
(dontaudit brewer kettled (process (signal)))
"""
# 가져올 타입 여덟 개. 순서를 정하지 않은 결과가 우연히 이름순이 되지 않게 많이 둔다
JARS = "".join(f"(type jar{i}_file)\n" for i in range(8))
JAR_LABELS = "".join(f"/data/jar{i}(/.*)?  u:object_r:jar{i}_file:s0\n" for i in range(8))


def added(rules="", labels="", version="34.0\n", seapp=""):
    """vendor 정책에 rules, vendor_file_contexts에 labels를 더했을 때 system_ext에 더할 내용."""
    mappings = [text.replace("_34_0", "_" + version.strip().replace(".", "_")) for text in (MAPPING, MAPPING_EXT, MAPPING_PRODUCT)]
    return additions(Platform([SYSTEM, SYSTEM_EXT, PRODUCT], ["", PLATFORM_LABELS, ""], mappings),
                     Vendor(VENDOR + rules, VENDOR_LABELS + labels, version, PASSWD), seapp)


def moved(rules, **vendor):
    """vendor 정책에 더한 rules 가운데 옮겨진 규칙."""
    return [line for line in added(rules, **vendor).policy.splitlines()
            if line.startswith(("(allow", "(dontaudit", "(typetransition"))]


class StatementsTest(unittest.TestCase):
    def test_comments_strings_and_nesting(self):
        text = ';; (type no)\n(a (b (c d) ()) "x; (y) z") ; (e)\n(f)(g\n  h)\n'
        self.assertEqual(statements(text), [["a", ["b", ["c", "d"], []], '"x; (y) z"'], ["f"], ["g", "h"]])

    def test_broken_policy_is_refused(self):
        for text in (SYSTEM.rstrip()[:-1], SYSTEM + ")", SYSTEM + "allow"):
            with self.subTest(text[-20:]), self.assertRaises(ValueError):
                statements(text)


class PolicyTest(unittest.TestCase):
    def test_whole_text(self):
        """기반 이미지는 SHA-256으로 대조하므로 순서까지 같아야 한다. 타입과 묶음은 이름순, 규칙은 vendor의 순서다."""
        self.assertEqual(added(RULES).policy, ADDED_POLICY)

    def test_text_does_not_depend_on_the_process(self):
        """집합의 순서는 프로세스마다 다르다. 해시 시드를 바꿔도 세 파일에 더할 글이 같아야 한다."""
        code = ("import sys; sys.path.insert(0, sys.argv[1]); import test_oneui_policy as t\n"
                "print(repr(t.added(t.RULES + t.JARS, t.JAR_LABELS)))")
        for seed in ("1", "2", "3"):
            out = subprocess.run([sys.executable, "-c", code, str(Path(__file__).parent)], check=True, text=True,
                                 capture_output=True, env={**os.environ, "PYTHONHASHSEED": seed}).stdout
            self.assertEqual(out.strip(), repr(added(RULES + JARS, JAR_LABELS)), seed)

    def test_rules_between_platform_names_are_moved(self):
        for rule in ("(allow brewer_34_0 self (capability (net_admin)))",
                     "(allow brewer_34_0 kettled_34_0 (process (signal)))",
                     "(allow tea_file_34_0 shop_dir_34_0 (filesystem (associate)))",  # 주체가 프로세스가 아니다
                     "(allow file_type shop_dir_34_0 (filesystem (associate)))",
                     "(allow brewer_34_0 stock_data_file (file (read write)))",  # 시스템 경로에 붙어 가져온 타입
                     "(allowx brewer_34_0 tea_file_34_0 (ioctl file ((range 0x10 0x1f) 0x42)))",
                     "(typetransition brewer_34_0 shop_dir_34_0 file menu_file)"):
            with self.subTest(rule):
                self.assertEqual(moved(rule), [rule.replace("_34_0", "")])

    def test_other_rules_stay_with_the_vendor(self):
        for why, rule in {
            "주체가 vendor에만 있다": "(allow cooler tea_file_34_0 (file (read)))",
            "대상이 vendor에만 있다": "(allow brewer_34_0 ice_file (file (read)))",
            "묶음에 vendor 타입만 남는다": "(allow base_typeattr_3_34_0 tea_file_34_0 (file (read)))",
            "결과가 vendor에만 있다": "(typetransition brewer_34_0 shop_dir_34_0 file ice_file)",
            "지금 플랫폼에는 없는 타입이다": "(allow brewer_34_0 old_file_34_0 (file (read)))",
            "대응 파일에 없는 이름이다": "(allow brewer_34_0 card_file_34_0 (file (read)))",
            "주체가 vendor 데몬이다": "(allow kettled_34_0 tea_file_34_0 (file (read)))",
            "주체가 vendor 데몬인 전이다": "(typetransition kettled_34_0 shop_dir_34_0 file menu_file)",
            "플랫폼에 이미 있다": "(allow brewer_34_0 tea_file_34_0 (file (read)))",
            "허용하는 문장이 아니다": "(neverallow brewer_34_0 menu_file_34_0 (file (write)))",
        }.items():
            with self.subTest(why):
                self.assertEqual(added(rule).policy, added().policy)

    def test_name_that_was_split_reaches_every_type(self):
        self.assertEqual(moved("(allow brewer_34_0 cup_file_34_0 (file (write)))"),
                         ["(allow brewer cup_file (file (write)))", "(allow brewer mug_file (file (write)))"])

    def test_groups_are_limited_to_what_the_terminal_has(self):
        """속성이나 묶음이 주체면 시스템 프로세스에만 준다. vendor만 아는 타입은 단말에 없으므로 묶음에서 뺀다."""
        for rule, expected in {
            "(allow domain menu_file_34_0 (file (read)))":
                ["(typeattribute sv_core_domain)", "(typeattributeset sv_core_domain (and (domain) (coredomain)))",
                 "(allow sv_core_domain menu_file (file (read)))"],
            "(allow base_typeattr_2_34_0 menu_file_34_0 (file (read)))":
                ["(typeattribute sv_base_typeattr_2)", "(typeattributeset sv_base_typeattr_2 (and (domain) (all)))",
                 "(typeattribute sv_core_base_typeattr_2)",
                 "(typeattributeset sv_core_base_typeattr_2 (and (sv_base_typeattr_2) (coredomain)))",
                 "(allow sv_core_base_typeattr_2 menu_file (file (read)))"],
            "(allow brewer_34_0 cold_type (file (read)))":
                ["(typeattribute sv_cold_type)", "(typeattributeset sv_cold_type (stock_data_file))",
                 "(allow brewer sv_cold_type (file (read)))"],
            "(typeattributeset cold_type (menu_file_34_0))(allow brewer_34_0 cold_type (file (read)))":  # 문장 두 개에 나뉜 묶음
                ["(typeattribute sv_cold_type)", "(typeattributeset sv_cold_type (or (stock_data_file) (menu_file)))",
                 "(allow brewer sv_cold_type (file (read)))"],
            "(allow brewer_34_0 base_typeattr_4_34_0 (process (signal)))":  # 묶음 안의 묶음
                ["(typeattribute sv_base_typeattr_1)", "(typeattributeset sv_base_typeattr_1 (and (domain) (not (kettled))))",
                 "(typeattribute sv_base_typeattr_4)",
                 "(typeattributeset sv_base_typeattr_4 (and (domain) (not (sv_base_typeattr_1))))",
                 "(allow brewer sv_base_typeattr_4 (process (signal)))"],
        }.items():
            with self.subTest(rule):
                before = added().policy.splitlines()
                self.assertEqual([line for line in added(rule).policy.splitlines() if line not in before], expected)

    def test_attributes_of_system_types_are_moved(self):
        """vendor가 시스템 타입을 넣은 속성도 옮긴다. "guest만 빼고"라는 규칙이 빠진 guest 때문에 넓어지면 안 된다."""
        rules = ("(typeattributeset guest (server_34_0 kettled_34_0 cooler))"
                 "(typeattributeset file_type (tea_file_34_0))"  # 플랫폼이 이미 넣었다
                 "(typeattribute base_typeattr_5_34_0)"
                 "(typeattributeset base_typeattr_5_34_0 (and (domain) (not (guest))))"
                 "(allow base_typeattr_5_34_0 menu_file_34_0 (file (read)))")
        policy = added(rules).policy
        self.assertIn("(typeattributeset guest (server))\n", policy)
        self.assertIn("(typeattributeset file_type (stock_data_file order_socket))\n", policy)
        self.assertIn("(typeattributeset sv_base_typeattr_5 (and (domain) (not (guest))))\n", policy)

    def test_vendor_can_name_a_system_process(self):
        """플랫폼 타입을 시스템 프로세스(coredomain)로 정하는 문장이 vendor에만 있을 수 있다."""
        rule = "(allow kettled_34_0 menu_file_34_0 (file (read)))"
        self.assertEqual(moved("(typeattributeset coredomain (kettled_34_0))" + rule),
                         ["(allow kettled menu_file (file (read)))"])

    def test_suffix_comes_from_the_vendor_version(self):
        rule = "(allow brewer_202604 menu_file_202604 (file (read)))"
        self.assertEqual(moved(rule, version="202604\n"), ["(allow brewer menu_file (file (read)))"])
        self.assertEqual(moved(rule), [])


class ContextsTest(unittest.TestCase):
    def test_labels_of_system_paths_are_moved(self):
        """줄은 그대로 옮기고, vendor만 선언한 타입이면 선언도 가져온다."""
        for path in ("/data/ice", "/dev/socket/ice", "/metadata/ice", "/cache/ice", "/mnt/ice", "/efs/ice",
                     "/system/bin/ice", "/system_ext/ice", "/product/ice"):
            with self.subTest(path):
                line = f"{path}(/.*)?  --  u:object_r:ice_file:s0"
                result = added(labels=line + "\n")
                self.assertEqual(result.file_contexts, SYSTEM_LABELS + line + "\n")
                self.assertIn("(type ice_file)\n(roletype object_r ice_file)\n", result.policy)
                self.assertIn("(typeattributeset file_type (ice_file stock_data_file order_socket))\n", result.policy)

    def test_platform_type_moves_without_a_declaration(self):
        line = "/data/tea(/.*)?  u:object_r:tea_file:s0"
        result = added(labels=line)
        self.assertEqual(result.file_contexts.splitlines()[-1], line)
        self.assertEqual(result.policy, added().policy)

    def test_other_labels_stay_with_the_vendor(self):
        for why, line in {
            "vendor의 폴더다": "/data/vendor/ice(/.*)?  u:object_r:ice_file:s0",
            "vendor의 사용자별 폴더다": "/data/vendor_de/ice(/.*)?  u:object_r:ice_file:s0",
            "vendor가 마운트한다": "/mnt/vendor/ice(/.*)?  u:object_r:ice_file:s0",
            "장치 파일이다": "/dev/ice  u:object_r:ice_file:s0",
            "이름이 비슷할 뿐이다": "/data_mirror/ice  u:object_r:ice_file:s0",
            "플랫폼이 이미 라벨을 정했다": "/data/menu(/.*)?  u:object_r:ice_file:s0",
            "아무도 선언하지 않은 타입이다": "/data/lost(/.*)?  u:object_r:lost_file:s0",
            "라벨을 붙이지 않는 경로다": "/data/none(/.*)?  <<none>>",
            "주석이다": "# /data/ice  u:object_r:ice_file:s0",
        }.items():
            with self.subTest(why):
                self.assertEqual(added(labels=line), added())

    def test_seapp_users_are_repeated_by_number(self):
        """user=vendor_<이름>은 이름을 아는 vendor에서만 통한다. 다른 vendor에서는 같은 앱이 oem_<uid>로 보인다."""
        rest = "seinfo=platform name=com.example.brew domain=brewer type=menu_file levelFrom=all\n"
        seapp = ("# user=vendor_brew domain=no\n"
                 f"user=vendor_brew {rest}"
                 "  user=vendor_ice domain=brewer type=tea_file  \n"
                 "user=vendor_brewery domain=brewer type=tea_file\n"  # passwd에 없는 이름이다
                 "user=_app domain=brewer type=tea_file\n")
        self.assertEqual(added(seapp=seapp).seapp_contexts,
                         f"user=oem_5010 {rest}user=oem_5020 domain=brewer type=tea_file\n")


if __name__ == "__main__":
    unittest.main()
