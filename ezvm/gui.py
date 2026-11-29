"""A small window over the same spin-up flow as the command line (tkinter, no extra installs)."""
from __future__ import annotations

import os
import queue
import subprocess
import threading
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox, ttk

from .catalog import ARCHES, CATALOG, host_arch
from .core import Spec, host_cpus, host_memory_mb, spin_up, suggested
from .vbox import INSTALL_URL, WINGET_ID, VBox, find_vboxmanage

CUSTOM = "Your own ISO file..."


class App:
    def __init__(self, root: tk.Tk):
        self.root = root
        self.events: queue.Queue = queue.Queue()
        self.busy = False
        root.title("ez-vm-spinup")
        root.minsize(560, 520)

        f = ttk.Frame(root, padding=12)
        f.pack(fill="both", expand=True)
        f.columnconfigure(1, weight=1)
        row = 0

        self.vbox_label = ttk.Label(f)
        self.vbox_label.grid(row=row, column=0, columnspan=2, sticky="w")
        self.install_button = ttk.Button(f, text="Install VirtualBox", command=self.install_virtualbox)
        row += 1

        ttk.Label(f, text="Image").grid(row=row, column=0, sticky="w", pady=(10, 2))
        self.choices = {i.title: i for i in CATALOG.values()}
        self.image_var = tk.StringVar(value=next(iter(self.choices)))
        image_box = ttk.Combobox(f, textvariable=self.image_var, state="readonly",
                                 values=[*self.choices, CUSTOM])
        image_box.grid(row=row, column=1, columnspan=2, sticky="ew", pady=(10, 2))
        image_box.bind("<<ComboboxSelected>>", lambda _: self.on_image())
        row += 1

        ttk.Label(f, text="Processor").grid(row=row, column=0, sticky="w", pady=2)
        self.arch_choices = {f"Auto: {ARCHES[host_arch()]}": None, **{v: k for k, v in ARCHES.items()}}
        self.arch_var = tk.StringVar(value=next(iter(self.arch_choices)))
        arch_box = ttk.Combobox(f, textvariable=self.arch_var, state="readonly", values=list(self.arch_choices))
        arch_box.grid(row=row, column=1, columnspan=2, sticky="ew", pady=2)
        arch_box.bind("<<ComboboxSelected>>", lambda _: self.on_image())
        row += 1
        self.image_note = ttk.Label(f, foreground="gray", wraplength=420)
        self.image_note.grid(row=row, column=1, columnspan=2, sticky="w")
        row += 1

        ttk.Label(f, text="ISO file").grid(row=row, column=0, sticky="w")
        self.iso_var = tk.StringVar()
        self.iso_entry = ttk.Entry(f, textvariable=self.iso_var)
        self.iso_entry.grid(row=row, column=1, sticky="ew")
        self.browse = ttk.Button(f, text="Browse...", command=self.pick_iso)
        self.browse.grid(row=row, column=2, padx=(6, 0))
        row += 1

        self.name_var = tk.StringVar()
        row = self._field(f, row, "VM name", ttk.Entry(f, textvariable=self.name_var), "blank: automatic")

        ram = host_memory_mb() or 65536
        self.cpus_var, self.mem_var, self.disk_var = tk.IntVar(), tk.IntVar(), tk.IntVar()
        row = self._field(f, row, "CPUs", ttk.Spinbox(f, from_=1, to=host_cpus(), textvariable=self.cpus_var,
                                                      width=8), f"this PC has {host_cpus()}")
        row = self._field(f, row, "Memory (MB)", ttk.Spinbox(f, from_=512, to=ram, increment=256,
                                                             textvariable=self.mem_var, width=8),
                          f"this PC has {ram} MB" if host_memory_mb() else "")
        self.disk_box = ttk.Spinbox(f, from_=10, to=2000, textvariable=self.disk_var, width=8)
        row = self._field(f, row, "Disk (GB)", self.disk_box, "")

        self.user_var, self.pw_var = tk.StringVar(value="user"), tk.StringVar()
        self.user_entry = ttk.Entry(f, textvariable=self.user_var)
        row = self._field(f, row, "Username", self.user_entry, "")
        self.pw_entry = ttk.Entry(f, textvariable=self.pw_var, show="•")
        row = self._field(f, row, "Password", self.pw_entry, "blank: generate one")

        ttk.Label(f, text="When ready").grid(row=row, column=0, sticky="w", pady=(6, 0))
        self.start_var = tk.StringVar(value="gui")
        modes = ttk.Frame(f)
        modes.grid(row=row, column=1, columnspan=2, sticky="w", pady=(6, 0))
        for value, text in (("gui", "Start with a window"), ("headless", "Start in background"),
                            ("none", "Don't start")):
            ttk.Radiobutton(modes, text=text, value=value, variable=self.start_var).pack(side="left", padx=(0, 10))
        row += 1

        actions = ttk.Frame(f)
        actions.grid(row=row, column=0, columnspan=3, sticky="ew", pady=10)
        self.go = ttk.Button(actions, text="Spin up", command=self.start)
        self.go.pack(side="left")
        self.dry_var = tk.BooleanVar()
        ttk.Checkbutton(actions, text="Dry run (only show the steps)", variable=self.dry_var).pack(side="left", padx=10)
        row += 1

        self.bar = ttk.Progressbar(f, mode="determinate", maximum=1000)
        self.bar.grid(row=row, column=0, columnspan=3, sticky="ew")
        row += 1
        self.status = ttk.Label(f, text="")
        self.status.grid(row=row, column=0, columnspan=3, sticky="w")
        row += 1

        self.log_box = tk.Text(f, height=10, wrap="word", state="disabled")
        self.log_box.grid(row=row, column=0, columnspan=3, sticky="nsew", pady=(6, 0))
        f.rowconfigure(row, weight=1)

        self.check_virtualbox()
        self.on_image()
        root.after(100, self.poll)

    def _field(self, f, row, label, widget, hint):
        ttk.Label(f, text=label).grid(row=row, column=0, sticky="w", pady=2)
        widget.grid(row=row, column=1, sticky="w" if isinstance(widget, ttk.Spinbox) else "ew", pady=2)
        if hint:
            ttk.Label(f, text=hint, foreground="gray").grid(row=row, column=2, sticky="w", padx=(6, 0))
        return row + 1

    # ---- state -------------------------------------------------------------

    def image(self):
        return self.choices.get(self.image_var.get())

    def arch(self):
        """The chosen processor type; None means this PC's."""
        return self.arch_choices.get(self.arch_var.get())

    def source(self):
        image = self.image()
        return image.sources.get(self.arch() or host_arch()) if image else None

    def check_virtualbox(self):
        exe = find_vboxmanage()
        if exe:
            try:
                version = VBox(exe).version()
            except Exception:
                version = "?"
            self.vbox_label.config(text=f"VirtualBox {version} found", foreground="green")
            self.install_button.grid_forget()
        else:
            self.vbox_label.config(text="VirtualBox isn't installed. Dry runs still work.", foreground="red")
            self.install_button.grid(row=0, column=2, sticky="e")

    def on_image(self):
        image, source = self.image(), self.source()
        arch = self.arch() or host_arch()
        custom = image is None
        for w in (self.iso_entry, self.browse):
            w.config(state="normal" if custom else "disabled")
        prebuilt = bool(source and source.kind == "prebuilt")
        manual = bool(source and not source.unattended) or (custom and arch == "arm64")
        self.disk_box.config(state="disabled" if prebuilt else "normal")
        for w in (self.user_entry, self.pw_entry):
            w.config(state="disabled" if prebuilt or manual else "normal")

        go = True
        if custom:
            note = "VirtualBox installs it by itself if it recognises the OS; otherwise you click through it."
            if arch == "arm64":
                note = "ARM: you click through the OS installer yourself and create the account there."
        elif not source:
            note, go = image.missing.get(arch, f"No {ARCHES[arch]} version of this image."), False
        else:
            note = source.notes
            if prebuilt:
                note += f". Login: {'/'.join(source.login)}"
            elif manual:
                note += ". You create the account in the installer."
        if arch != host_arch():
            note += f"\nThis PC is {ARCHES[host_arch()]}, so VirtualBox can't run this VM here."
        self.image_note.config(text=note, foreground="gray" if go else "red")
        self.go.config(state="normal" if go and not self.busy else "disabled")
        self.set_defaults(*suggested(image))

    def set_defaults(self, cpus, memory, disk):
        self.cpus_var.set(cpus)
        self.mem_var.set(memory)
        self.disk_var.set(disk or 20)

    def pick_iso(self):
        path = filedialog.askopenfilename(filetypes=[("Disk images", "*.iso"), ("All files", "*.*")])
        if not path:
            return
        self.iso_var.set(path)
        exe = find_vboxmanage()
        if exe:  # size the defaults for what's on the ISO (Windows wants more)
            self.root.config(cursor="watch")
            self.root.update()
            try:
                info = VBox(exe).detect_iso(Path(path))
                self.set_defaults(*suggested(None, info.get("OSTypeId")))
                self.log(f"VirtualBox sees this ISO as: {info.get('OSVersion') or info.get('OSTypeId') or 'unknown'}")
            except Exception as e:
                self.log(f"Couldn't inspect the ISO: {e}")
            finally:
                self.root.config(cursor="")

    def install_virtualbox(self):
        if os.name != "nt":
            messagebox.showinfo("Install VirtualBox", f"Install VirtualBox from {INSTALL_URL}")
            return
        if not messagebox.askyesno("Install VirtualBox",
                                   "Install VirtualBox with winget? A console window opens and Windows "
                                   "asks for permission. Reopen ez-vm-spinup when it's done."):
            return
        subprocess.Popen(["winget", "install", "--id", WINGET_ID, "--exact"],
                         creationflags=getattr(subprocess, "CREATE_NEW_CONSOLE", 0))

    # ---- running -----------------------------------------------------------

    def spec(self) -> Spec:
        image = self.image()
        iso = self.iso_var.get().strip()
        if image is None and not iso:
            raise ValueError("Choose an ISO file")
        source = self.source()
        prebuilt = bool(source and source.kind == "prebuilt")
        return Spec(
            image=image, iso=Path(iso) if image is None else None, arch=self.arch(),
            name=self.name_var.get().strip() or None,
            cpus=self.cpus_var.get(), memory_mb=self.mem_var.get(),
            disk_gb=None if prebuilt else self.disk_var.get(),
            user=self.user_var.get().strip() or "user",
            password=None if prebuilt else (self.pw_var.get() or None),
            start=self.start_var.get(),
        )

    def start(self):
        if self.busy:
            return
        try:
            spec = self.spec()
            vbox = VBox(dry_run=self.dry_var.get(), log=self.log_threadsafe)
        except (ValueError, tk.TclError, RuntimeError) as e:
            messagebox.showerror("ez-vm-spinup", str(e) if not isinstance(e, tk.TclError) else "Check the numbers")
            return
        self.busy = True
        self.go.config(state="disabled")
        self.bar.config(value=0)
        threading.Thread(target=self.work, args=(spec, vbox), daemon=True).start()

    def work(self, spec, vbox):
        try:
            result = spin_up(spec, vbox, log=self.log_threadsafe,
                             progress=lambda label, done, total: self.events.put(("progress", label, done, total)))
            self.events.put(("done", result, vbox.dry_run))
        except Exception as e:
            self.events.put(("error", str(e)))

    def log_threadsafe(self, text):
        self.events.put(("log", text))

    def log(self, text):
        self.log_box.config(state="normal")
        self.log_box.insert("end", text + "\n")
        self.log_box.see("end")
        self.log_box.config(state="disabled")

    def poll(self):
        try:
            while True:
                kind, *data = self.events.get_nowait()
                if kind == "log":
                    self.log(data[0])
                    self.status.config(text=data[0].strip()[:90])
                elif kind == "progress":
                    label, done, total = data
                    if total:
                        self.bar.config(value=done * 1000 / total)
                        self.status.config(text=f"{label}: {done * 100 / total:.1f}%  "
                                                f"({done / 2**30:.2f} of {total / 2**30:.2f} GB)")
                elif kind == "done":
                    self.finish(*data)
                elif kind == "error":
                    self.busy = False
                    self.go.config(state="normal")
                    self.log(f"Error: {data[0]}")
                    self.status.config(text="Failed")
                    messagebox.showerror("ez-vm-spinup", data[0])
        except queue.Empty:
            pass
        self.root.after(100, self.poll)

    def finish(self, result, dry_run):
        self.busy = False
        self.go.config(state="normal")
        self.bar.config(value=1000)
        if dry_run:
            self.status.config(text="Dry run done: those are the steps a real run takes")
            return
        lines = [f"VM {result.name} is ready."]
        if result.login:
            lines.append(f"Login: {result.login[0]} / {result.login[1]}")
            if result.password_generated:
                lines.append("(Generated; also saved in the VM's description in VirtualBox.)")
        lines += result.notes
        self.log("\n".join(lines))
        self.status.config(text=f"Done: {result.name}")
        messagebox.showinfo("ez-vm-spinup", "\n\n".join(lines))


def main():
    root = tk.Tk()
    App(root)
    root.mainloop()


if __name__ == "__main__":
    main()
