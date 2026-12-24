import sys, re, pathlib
here = pathlib.Path(__file__).resolve().parent
SRC = (here.parent / "feed-04-install.html").read_text()
arr = lambda n: re.search(r"const " + n + r" = \[.*?\n\];", SRC, re.S).group(0)
(pathlib.Path(sys.argv[1]) / "live2.html").write_text((here / "live2.src.html").read_text().replace("/*RECORDING*/", arr("INSTALL_OUT") + "\n" + arr("DOCTOR_OUT")))
