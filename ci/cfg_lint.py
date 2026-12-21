"""Config lint of the repo's Klipper config (FG9).

    python3 -I ci/cfg_lint.py [REPO]      (REPO defaults to the current dir)

Checks, on the root *.cfg and custom/*.cfg files:
  1. klippy-style parse: every line is cut at its first '#', then read with
     RawConfigParser(strict=False, inline_comment_prefixes=(';', '#'))
  2. includes: a non-glob [include X] must exist (relative to the file);
     a glob include is always fine (klippy skips a glob that matches nothing)
  3. plugin list: a section named after custom/<name>.py needs <name> in
     the PLUGINS= line of custom/k1max-boot.sh, and every PLUGINS entry needs
     its custom/<name>.py
  4. [phase_correction] in tuning.cfg is a FAIL: since W4 Task 11 the
     section lives in custom/phase_correction.cfg, which tuning.cfg's
     phase_correction*.cfg glob include loads when the plugin is installed
  5. jinja: the gcode: of every gcode_macro and delayed_gcode compiles in
     klippy's environment; "SKIP jinja2" without jinja2
  6. unused options (Kalico error_on_unused_config_options): each plugin
     section is loaded through tests/klippy_stub.py and an option the plugin
     never read is a FAIL; a load error or a stub without `accessed` is SKIP
  7. sibling imports: a listed plugin that imports X, where custom/X.py
     exists, needs X in PLUGINS (klippy can only import linked files)
  8. network contract: tuning.cfg [lidar] service: must be
     HELPER_ADDR:LIDAR_SERVICE_PORT from custom/k1max-net.env

Output lines: "FAIL file:line what", "SKIP what", "INFO ...". Exit 1 on any
FAIL, 2 on a usage error. Option and value text of the config is never
printed beyond option names (the config holds no secrets, but stay terse).
"""
import ast
import configparser
import glob
import importlib.util
import os
import re
import sys

TOOL_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SECTION_RE = re.compile(r"^\[(?P<header>[^]]+)\]")
OPTION_RE = re.compile(r"^(?P<key>[^:=\s][^:=]*?)\s*[:=]")
GLOB_CHARS = "*?["
PHASE_INCLUDE_RE = re.compile(r"(^|/)phase_correction[^/]*\.cfg$")


class Lint:
    def __init__(self, repo):
        self.repo = os.path.abspath(repo)
        self.failed = False
        self.files = []         # [CfgFile]
        self.plugins = None     # PLUGINS entries, None when the line is missing
        self.plugins_line = 0

    # --- output ------------------------------------------------------------
    def fail(self, where, line, what):
        self.failed = True
        print("FAIL %s:%d %s" % (where, line, what))

    @staticmethod
    def skip(what):
        print("SKIP %s" % what)

    @staticmethod
    def info(what):
        print("INFO %s" % what)

    def rel(self, path):
        return os.path.relpath(path, self.repo)

    def custom_py(self, name):
        return os.path.join(self.repo, "custom", name + ".py")

    # --- input -------------------------------------------------------------
    def cfg_paths(self):
        paths = []
        for d in (self.repo, os.path.join(self.repo, "custom")):
            for p in sorted(glob.glob(os.path.join(d, "*.cfg"))):
                # SAVE_CONFIG backups (printer-YYYYMMDD_HHMMSS.cfg) are not ours
                if re.match(r"printer-[0-9]", os.path.basename(p)):
                    continue
                paths.append(p)
        return paths

    def read_plugins(self):
        boot = os.path.join(self.repo, "custom", "k1max-boot.sh")
        try:
            with open(boot) as f:
                lines = f.read().split("\n")
        except OSError:
            self.fail("custom/k1max-boot.sh", 0, "missing: no PLUGINS= list")
            return
        for n, line in enumerate(lines, 1):
            m = re.match(r'^PLUGINS="([^"]*)"', line)
            if m:
                self.plugins = m.group(1).split()
                self.plugins_line = n
                return
        self.fail("custom/k1max-boot.sh", 0, 'no PLUGINS="..." line')

    # --- 1. parse ----------------------------------------------------------
    def parse_all(self):
        for path in self.cfg_paths():
            cf = CfgFile(path, self.rel(path))
            err = cf.parse()
            if err is not None:
                self.fail(cf.rel, err[0], "parse error: %s" % err[1])
            self.files.append(cf)

    # --- 2. includes -------------------------------------------------------
    def check_includes(self):
        for cf in self.files:
            for line, target in cf.includes:
                if any(c in target for c in GLOB_CHARS):
                    continue
                path = os.path.join(os.path.dirname(cf.path), target)
                if not os.path.isfile(path):
                    self.fail(cf.rel, line, "include %s does not exist" % target)

    # --- 3. plugin list ----------------------------------------------------
    def check_plugin_list(self):
        if self.plugins is None:
            return
        for name in self.plugins:
            if not os.path.isfile(self.custom_py(name)):
                self.fail("custom/k1max-boot.sh", self.plugins_line,
                          "PLUGINS lists %s, custom/%s.py does not exist"
                          % (name, name))
        for cf in self.files:
            for sec in cf.sections:
                name = sec.plugin
                if (os.path.isfile(self.custom_py(name))
                        and name not in self.plugins):
                    self.fail(cf.rel, sec.line,
                              "[%s] needs %s in PLUGINS of custom/k1max-boot.sh"
                              % (sec.name, name))

    # --- 4. [phase_correction] in tuning.cfg -------------------------------
    def check_phase_correction(self):
        for cf in self.files:
            if cf.rel != "tuning.cfg":
                continue
            guarded = any(PHASE_INCLUDE_RE.search(t) for _, t in cf.includes)
            for sec in cf.sections:
                if sec.name != "phase_correction":
                    continue
                self.fail(cf.rel, sec.line,
                          "[phase_correction] must not be in tuning.cfg: "
                          + ("the phase_correction*.cfg include provides it"
                             if guarded else
                             "use [include /usr/data/k1max/"
                             "phase_correction*.cfg] (custom/"
                             "phase_correction.cfg; Klipper stops when the "
                             "plugin is missing)"))

    # --- 5. jinja ----------------------------------------------------------
    def check_jinja(self):
        try:
            import jinja2
        except ImportError:
            self.skip("jinja2")
            return
        env = jinja2.Environment(
            '{%', '%}', '{', '}',
            extensions=['jinja2.ext.do', 'jinja2.ext.loopcontrols'])
        for cf in self.files:
            for sec in cf.sections:
                kind = sec.name.split()[0]
                if kind not in ("gcode_macro", "delayed_gcode"):
                    continue
                src = sec.options.get("gcode")
                if src is None:
                    continue
                try:
                    env.from_string(src)
                except jinja2.TemplateSyntaxError as e:
                    line = sec.option_lines.get("gcode", sec.line)
                    self.fail(cf.rel, line + (e.lineno or 1) - 1,
                              "[%s] gcode: jinja: %s" % (sec.name, e.message))
                except Exception as e:      # any other compile error
                    self.fail(cf.rel, sec.option_lines.get("gcode", sec.line),
                              "[%s] gcode: jinja: %s: %s"
                              % (sec.name, type(e).__name__, e))

    # --- 6. unused options -------------------------------------------------
    def load_stub(self):
        path = os.path.join(TOOL_ROOT, "tests", "klippy_stub.py")
        if "klippy_stub" in sys.modules:
            return sys.modules["klippy_stub"]
        spec = importlib.util.spec_from_file_location("klippy_stub", path)
        mod = importlib.util.module_from_spec(spec)
        sys.modules["klippy_stub"] = mod
        try:
            spec.loader.exec_module(mod)
        except BaseException:
            sys.modules.pop("klippy_stub", None)
            raise
        return mod

    def check_unused_options(self):
        targets = [(cf, sec) for cf in self.files for sec in cf.sections
                   if os.path.isfile(self.custom_py(sec.plugin))]
        if not targets:
            return
        try:
            stub = self.load_stub()
        except Exception as e:
            self.skip("unused options: tests/klippy_stub.py does not load "
                      "(%s)" % type(e).__name__)
            return
        everything = {}
        for cf in self.files:
            for sec in cf.sections:
                everything.setdefault(sec.name, {}).update(sec.options)
        for cf, sec in targets:
            what = "unused options [%s] (%s)" % (sec.name, cf.rel)
            prefix = " " in sec.name
            func = "load_config_prefix" if prefix else "load_config"
            try:
                mod = stub.load_plugin(self.custom_py(sec.plugin))
                if not hasattr(mod, func):
                    self.skip("%s: custom/%s.py has no %s"
                              % (what, sec.plugin, func))
                    continue
                config = stub.FakeConfig(dict(sec.options), name=sec.name,
                                         sections=everything)
                getattr(mod, func)(config)
            except Exception as e:
                self.skip("%s: load error %s: %s"
                          % (what, type(e).__name__, str(e)[:120]))
                continue
            accessed = getattr(config, "accessed", None)
            if accessed is None:
                self.skip("%s: FakeConfig has no 'accessed'" % what)
                continue
            for opt in sorted(set(sec.options) - set(accessed)):
                self.fail(cf.rel, sec.option_lines.get(opt, sec.line),
                          "[%s] %s: option is never read by custom/%s.py"
                          % (sec.name, opt, sec.plugin))

    # --- 7. sibling imports ------------------------------------------------
    def check_sibling_imports(self):
        if self.plugins is None:
            return
        for name in self.plugins:
            path = self.custom_py(name)
            try:
                with open(path) as f:
                    tree = ast.parse(f.read(), filename=path)
            except (OSError, SyntaxError, ValueError):
                continue        # missing file: check 3; syntax: py37_check
            seen = set()
            for line, mod in imported_names(tree):
                if (mod == name or mod in seen
                        or not os.path.isfile(self.custom_py(mod))):
                    continue
                seen.add(mod)
                if mod not in self.plugins:
                    self.fail("custom/%s.py" % name, line,
                              "imports %s: custom/%s.py must be in PLUGINS of "
                              "custom/k1max-boot.sh" % (mod, mod))

    # --- 8. network contract -----------------------------------------------
    def check_lidar_service(self):
        env = read_env(os.path.join(self.repo, "custom", "k1max-net.env"))
        if not env.get("HELPER_ADDR") or not env.get("LIDAR_SERVICE_PORT"):
            return
        want = "%s:%s" % (env["HELPER_ADDR"], env["LIDAR_SERVICE_PORT"])
        for cf in self.files:
            if cf.rel != "tuning.cfg":
                continue
            for sec in cf.sections:
                if sec.name != "lidar" or "service" not in sec.options:
                    continue
                if sec.options["service"].strip() != want:
                    self.fail(cf.rel, sec.option_lines.get("service", sec.line),
                              "[lidar] service: must be %s "
                              "(HELPER_ADDR:LIDAR_SERVICE_PORT of "
                              "custom/k1max-net.env)" % want)

    def run(self):
        self.read_plugins()
        self.parse_all()
        self.check_includes()
        self.check_plugin_list()
        self.check_phase_correction()
        self.check_jinja()
        self.check_unused_options()
        self.check_sibling_imports()
        self.check_lidar_service()
        self.info("cfg_lint: %d file(s), %s"
                  % (len(self.files), "FAILED" if self.failed else "ok"))
        return 1 if self.failed else 0


class Section:
    def __init__(self, name, line):
        self.name = name
        self.line = line
        self.options = {}       # lower-case name -> value
        self.option_lines = {}  # lower-case name -> file line (first one)

    @property
    def plugin(self):
        return self.name.split()[0] if self.name.split() else ""


class CfgFile:
    def __init__(self, path, rel):
        self.path = path
        self.rel = rel
        self.sections = []      # [Section], in file order, includes left out
        self.includes = []      # [(line, target)]

    def parse(self):
        """Parse like klippy's configfile; return None or (line, message)."""
        try:
            with open(self.path) as f:
                raw = f.read().split("\n")
        except (OSError, UnicodeDecodeError) as e:
            return (0, "cannot read: %s" % e)
        lines = []
        index = []              # (line, header) of every non-include section
        opt_lines = {}          # section index -> {option: line}
        for n, line in enumerate(raw, 1):
            pos = line.find("#")
            if pos >= 0:
                line = line[:pos]
            m = SECTION_RE.match(line)
            header = m.group("header") if m else None
            if header is not None and header.startswith("include "):
                self.includes.append((n, header[8:].strip()))
                line = ""       # klippy handles it instead of the parser
            elif header is not None:
                index.append((n, header))
                opt_lines[len(index) - 1] = {}
            elif index:
                o = OPTION_RE.match(line)
                if o:
                    key = o.group("key").strip().lower()
                    opt_lines[len(index) - 1].setdefault(key, n)
            lines.append(line)
        parser = configparser.RawConfigParser(
            strict=False, inline_comment_prefixes=(';', '#'))
        try:
            parser.read_string("\n".join(lines), source=self.rel)
        except configparser.ParsingError as e:
            lineno = e.errors[0][0] if e.errors else 0
            return (lineno, "line not understood")
        except configparser.Error as e:
            return (getattr(e, "lineno", 0) or 0, e.message.split("\n")[0])
        # strict=False merges repeated sections; keep one Section per name at
        # its first header, with the merged options of every occurrence
        by_name = {}
        for i, (n, header) in enumerate(index):
            sec = by_name.get(header)
            if sec is None:
                sec = by_name[header] = Section(header, n)
                self.sections.append(sec)
            for key, ln in opt_lines[i].items():
                sec.option_lines.setdefault(key, ln)
        for sec in self.sections:
            if parser.has_section(sec.name):
                sec.options = dict(parser.items(sec.name))
        return None


def imported_names(tree):
    """(line, first name component) of every import in the module, at any
    depth (try/except fallbacks too)."""
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for a in node.names:
                yield node.lineno, a.name.split(".")[0]
        elif isinstance(node, ast.ImportFrom):
            if node.module:
                yield node.lineno, node.module.split(".")[0]
            elif node.level:
                for a in node.names:
                    yield node.lineno, a.name


def read_env(path):
    """KEY=value lines of an env file (never sourced)."""
    env = {}
    try:
        with open(path) as f:
            for line in f:
                m = re.match(r"^([A-Za-z_][A-Za-z0-9_]*)=(.*)$", line.strip())
                if m:
                    env[m.group(1)] = m.group(2).strip().strip("'\"")
    except OSError:
        pass
    return env


def main(argv):
    if len(argv) > 1 or (argv and argv[0].startswith("-")):
        sys.stderr.write("usage: cfg_lint.py [REPO]\n")
        return 2
    repo = argv[0] if argv else "."
    if not os.path.isdir(repo):
        sys.stderr.write("cfg_lint: %s is not a directory\n" % repo)
        return 2
    return Lint(repo).run()


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
