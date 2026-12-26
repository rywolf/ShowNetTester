"""Join the source parts in src/ and the screen into one file: shownet_tester.py

    python3 build.py
"""
import os
here = os.path.dirname(os.path.abspath(__file__))
src = os.path.join(here, "src")
parts = [open(os.path.join(src, n), encoding="utf-8").read() for n in ("core.py", "engine.py", "server.py")]
ui_path = os.path.join(src, "ui.html")
ui = open(ui_path, encoding="utf-8").read() if os.path.exists(ui_path) else "<h1>UI missing</h1>"
assert '"""' not in ui and not ui.rstrip().endswith("\\"), "UI cannot contain triple double-quotes"
code = "\n".join(parts)
marker = 'UI_HTML = None  # @@UI@@  (filled in by the build step; otherwise read from ui.html)'
assert marker in code
# The screen goes at the end of the file so the Python stays readable from the top.
code = code.replace(marker, "UI_HTML = None  # the screen (HTML) is defined at the bottom of this file")
tail = '\n\nif __name__ == "__main__":\n    main()\n'
assert code.rstrip().endswith(tail.strip())
code = code.rstrip()[: -len(tail.strip())].rstrip()
code += '\n\n\n# ----------------------------------------------------------------------------\n'
code += '# The control screen (one HTML page, served to your browser)\n'
code += '# ----------------------------------------------------------------------------\n'
code += 'UI_HTML = r"""' + ui + '"""\n' + tail
out = os.path.join(here, "shownet_tester.py")
open(out, "w", encoding="utf-8", newline="\n").write(code)
compile(code, out, "exec")
os.chmod(out, 0o755)
print("built", out, len(code.splitlines()), "lines")
