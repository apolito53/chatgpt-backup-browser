"""Tk requires the main thread. Run the native picker as a short-lived process."""
import sys
import tkinter as tk
from tkinter import filedialog

root = tk.Tk()
root.withdraw()
root.attributes("-topmost", True)
if sys.argv[1] == "folder":
    path = filedialog.askdirectory(parent=root, title="Select an extracted ChatGPT backup")
else:
    path = filedialog.askopenfilename(parent=root, title="Select a ChatGPT export",
                                      filetypes=[("ChatGPT export", "*.zip *.json *.html"), ("All files", "*")])
sys.stdout.buffer.write(path.encode("utf8"))
root.destroy()
