"""What a change touches beyond its calls: removed names still mentioned anywhere, and routes that return a class
whose fields changed. Both are things agents searched for with the map in hand (DolphinScheduler #18557, #18560)."""

from conftest import box, make_repo, run

from prmap.text import as_text

USER = """
    package app;
    public class User {
      private String name;
      private String password;
      public String getName() { return name; }
    }
"""
CTRL = """
    package app;
    @RestController
    @RequestMapping("/users")
    public class UserController {
      @GetMapping("/me") public Result<User> me() { return null; }
      @GetMapping("/all") public Result<List<User>> all() { return null; }
      @GetMapping("/count") public int count() { return 0; }
      @GetMapping("/old-report") public String oldReport() { return Flags.OLD_REPORT_FLAG; }
    }
"""
FLAGS = """
    package app;
    public class Flags {
      public static final String OLD_REPORT_FLAG = "x";
      public static final String KEPT_FLAG = "y";
    }
"""


def test_routes_that_return_a_class_whose_fields_changed_are_named(tmp_path):
    head_user = USER.replace("      private String password;", "      @JsonIgnore\n      private String password;")
    root = make_repo(tmp_path / "r", {"src/app/User.java": USER, "src/app/UserController.java": CTRL},
                     {"src/app/User.java": head_user, "src/app/UserController.java": CTRL})
    m = run(root)
    [o] = [o for o in m["other_changes"] if o["path"] == "src/app/User.java"]
    assert o["returned_by"]["class"] == "User"
    assert [r["label"] for r in o["returned_by"]["routes"]] == ["GET /users/all", "GET /users/me"]
    text = as_text(m)
    assert "  User's fields changed, so routes that return it may send something different" in text
    assert "    GET /users/me: UserController.me UserController.java:5" in text


def test_a_removal_says_whether_anything_still_mentions_what_it_removed(tmp_path):
    head_ctrl = "\n".join(line for line in CTRL.splitlines() if "old-report" not in line)
    head_flags = FLAGS.replace('      public static final String OLD_REPORT_FLAG = "x";\n', "")
    root = make_repo(tmp_path / "r",
                     {"src/app/UserController.java": CTRL, "src/app/Flags.java": FLAGS, "src/app/User.java": USER},
                     {"src/app/UserController.java": head_ctrl, "src/app/Flags.java": head_flags,
                      "src/app/User.java": USER, "docs/api.md": "The old-report endpoint is gone.\n"})
    m = run(root)
    assert box(m, "UserController.oldReport", "deleted")
    gone = m["removed_mentions"]
    assert gone["oldReport"] == {"kind": "method", "places": []}
    assert gone["OLD_REPORT_FLAG"]["kind"] == "constant" and gone["OLD_REPORT_FLAG"]["places"] == []
    assert gone["old-report"]["places"] == [{"path": "docs/api.md", "line": 1, "code": "The old-report endpoint is gone."}]
    text = as_text(m)
    assert "  no file at the head mentions oldReport (searched with git grep, every file)" in text
    assert "  old-report is still mentioned at: api.md:1" in text and "  docs/: api.md" in text
    assert "  no file at the head mentions OLD_REPORT_FLAG" in text
    assert text.count("mentions oldReport") == 1
