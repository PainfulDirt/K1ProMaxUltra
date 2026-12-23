# gdb script: like heap_gdb.py, and on each SIGUSR2 also counts LVGL objects
# per top-level subtree of the active screen (needs a build with symbols)
import gdb
gdb.execute("set pagination off")
gdb.execute("set debuginfod enabled off")
gdb.execute("set print thread-events off")
gdb.execute("handle SIGUSR2 stop print nopass")
gdb.execute("handle SIGPIPE nostop noprint pass")

def count(o):
    n = 1
    sa = o["spec_attr"]
    if int(sa) != 0:
        ch = sa["children"]
        for i in range(int(sa["child_cnt"])):
            n += count(ch[i])
    return n

def first_text(o, depth=0):
    """the first label text in a subtree, to name it"""
    try:
        cls = o["class_p"]
        if int(cls) == int(gdb.parse_and_eval("&lv_label_class")):
            t = o.cast(gdb.lookup_type("lv_label_t").pointer())["text"]
            if int(t) != 0:
                v = t.string(length=24, errors="replace")
                if v.strip() and all(ord(ch) < 0xF000 for ch in v[:2]):
                    return v.replace("\n", " ").replace("\0", "")
    except Exception:
        pass
    sa = o["spec_attr"]
    if int(sa) != 0 and depth < 12:
        for i in range(int(sa["child_cnt"])):
            r = first_text(sa["children"][i], depth + 1)
            if r:
                return r
    return ""

def detail(o, depth):
    sa = o["spec_attr"]
    rows = []
    if int(sa) != 0:
        for k in range(int(sa["child_cnt"])):
            c = sa["children"][k]
            rows.append((count(c), first_text(c)))
    rows.sort(reverse=True)
    return rows

def census():
    d = gdb.parse_and_eval("lv_disp_get_default()")
    out = []
    total = 0
    for i in range(int(d["screen_cnt"])):
        scr = d["screens"][i]
        sa = scr["spec_attr"]
        kids = []
        if int(sa) != 0:
            for k in range(int(sa["child_cnt"])):
                c = sa["children"][k]
                kids.append(count(c))
        total += 1 + sum(kids)
        out.append("screen %d: %d objs, top-level %s" % (i, 1 + sum(kids), sorted(kids, reverse=True)[:12]))
        if int(sa) != 0:
            for k in range(int(sa["child_cnt"])):
                c = sa["children"][k]
                if count(c) > 100:  # the app root: one level down, named
                    sa2 = c["spec_attr"]
                    for k2 in range(int(sa2["child_cnt"])):
                        c2 = sa2["children"][k2]
                        out.append("    %4d  %s" % (count(c2), first_text(c2)))
                        if count(c2) > 100:  # and the body / tabview below that
                            sa3 = c2["spec_attr"]
                            for k3 in range(int(sa3["child_cnt"])):
                                c3 = sa3["children"][k3]
                                out.append("        %4d  %s" % (count(c3), first_text(c3)))
                                if count(c3) > 60:
                                    sa4 = c3["spec_attr"]
                                    for k4 in range(int(sa4["child_cnt"])):
                                        c4 = sa4["children"][k4]
                                        out.append("            %4d  %s" % (count(c4), first_text(c4)))
                else:
                    out.append("  %4d  %s" % (count(c), first_text(c)))
    for name in ("top_layer", "sys_layer"):
        c = count(d[name]); total += c; out.append("%s: %d" % (name, c))
    gdb.write("CENSUS total %d\n%s\n" % (total, "\n".join(out)))

gdb.execute("run")
while True:
    try:
        if not gdb.selected_inferior().pid:
            break
        census()
        gdb.execute("call (void)malloc_stats()")
        gdb.execute("continue")
    except Exception as e:
        gdb.write("census error %s\n" % e)
        try:
            gdb.execute("continue")
        except gdb.error:
            break
