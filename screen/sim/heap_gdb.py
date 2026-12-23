# gdb script for heapcheck.py: run the screen; each SIGUSR2 prints glibc's
# malloc_stats() to its stderr (app.log) and lets it run on
import gdb
gdb.execute("set pagination off")
gdb.execute("set debuginfod enabled off")
gdb.execute("set print thread-events off")
gdb.execute("handle SIGUSR2 stop print nopass")
gdb.execute("handle SIGPIPE nostop noprint pass")
gdb.execute("run")
while True:
    try:
        if not gdb.selected_inferior().pid:
            break
        gdb.execute("call (void)malloc_stats()")
        gdb.execute("continue")
    except gdb.error:
        break
