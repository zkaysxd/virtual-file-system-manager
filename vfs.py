import re
import tkinter as tk
from tkinter import ttk, filedialog, messagebox, simpledialog
import json
import os
import math
import uuid

# ==========================================
# VIRTUAL FILE SYSTEM ENGINE
# ==========================================

BLOCK_SIZE = 4096
META_SIZE = 65536
DEFAULT_SIZE = 10 * 1024 * 1024
MAGIC = "MYVFS001"


class VirtualDisk:
    def __init__(self):
        self.path = None
        self.disk_size = 0
        self.meta = None

    def format(self, path, size=DEFAULT_SIZE):
        """Membuat disk baru dan Superblock."""
        if size <= META_SIZE:
            raise ValueError("Ukuran disk terlalu kecil.")

        self.path = path
        self.disk_size = size
        block_count = (size - META_SIZE) // BLOCK_SIZE

        self.meta = {
            "magic": MAGIC,
            "version": 1,
            "disk_size": size,
            "block_size": BLOCK_SIZE,
            "block_count": block_count,
            "next_inode": 2,
            "inodes": {
                "/": {
                    "id": 1,
                    "type": "dir",
                    "parent": None
                }
            }
        }

        with open(path, "wb") as f:
            f.truncate(size)

        self.save()

    def mount(self, path):
        """Membuka disk VFS yang sudah ada."""
        with open(path, "rb") as f:
            raw = f.read(META_SIZE)

        data = json.loads(raw.split(b"\0", 1)[0])

        if data.get("magic") != MAGIC:
            raise ValueError("File bukan Virtual Disk yang valid.")

        self.path = path
        self.meta = data
        self.disk_size = data["disk_size"]

    def save(self):
        """Menyimpan Superblock dan tabel inode."""
        raw = json.dumps(
            self.meta, separators=(",", ":")
        ).encode("utf-8")

        if len(raw) > META_SIZE:
            raise ValueError("Metadata disk penuh.")

        with open(self.path, "r+b") as f: # type: ignore
            f.seek(0)
            f.write(raw)
            f.write(b"\0" * (META_SIZE - len(raw)))

    def check(self):
        if self.meta is None:
            raise RuntimeError("Belum ada disk yang dibuka.")

    def normalize(self, path):
        path = "/" + path.strip("/")
        parts = []
        for p in path.split("/"):
            if p in ("", "."):
                continue
            if p == "..":
                if parts:
                    parts.pop()
            else:
                parts.append(p)
        return "/" + "/".join(parts) if parts else "/"

    def parent(self, path):
        path = self.normalize(path)
        if path == "/":
            return None
        return path.rsplit("/", 1)[0] or "/"

    def name(self, path):
        return self.normalize(path).rstrip("/").split("/")[-1]

    def exists(self, path):
        return self.normalize(path) in self.meta["inodes"] # type: ignore

    def get(self, path):
        path = self.normalize(path)
        if path not in self.meta["inodes"]:
            raise FileNotFoundError(path)
        return self.meta["inodes"][path]

    def check_parent(self, path):
        parent = self.parent(path)
        if parent not in self.meta["inodes"]:
            raise FileNotFoundError("Folder induk tidak ditemukan.")
        if self.get(parent)["type"] != "dir":
            raise NotADirectoryError(parent)

    def allocate(self, count, excluded=None):
        """Mengalokasikan blok kosong."""
        excluded = set(excluded or [])
        used = set(excluded)

        for inode in self.meta["inodes"].values():
            if inode["type"] == "file":
                used.update(inode["blocks"])

        free = [
            i for i in range(self.meta["block_count"])
            if i not in used
        ]

        if len(free) < count:
            raise OSError("Ruang disk tidak cukup.")

        return free[:count]

    def mkdir(self, path):
        self.check()
        path = self.normalize(path)

        if path == "/":
            raise FileExistsError("Folder root sudah ada.")

        if self.exists(path):
            existing = self.get(path)

            if existing["type"] == "dir":
                raise FileExistsError("Folder dengan nama tersebut sudah ada.")

            raise FileExistsError("File dengan nama tersebut sudah ada.")

        self.check_parent(path)

        self.meta["inodes"][path] = {
            "id": self.meta["next_inode"],
            "type": "dir",
            "parent": self.parent(path)
        }

        self.meta["next_inode"] += 1
        self.save()

    def write(self, path, content):
        """Create atau write file virtual."""
        self.check()
        path = self.normalize(path)

        if path == "/":
            raise ValueError("Path tidak valid.")

        self.check_parent(path)

        old = self.meta["inodes"].get(path)

        if old and old["type"] != "file":
            raise IsADirectoryError(path)

        encoded = content.encode("utf-8")
        count = math.ceil(len(encoded) / BLOCK_SIZE)
        old_blocks = old["blocks"] if old else []

        blocks = self.allocate(count, old_blocks)

        # Simpan data ke blok fisik dalam disk.vfs
        with open(self.path, "r+b") as f:
            for i, block in enumerate(blocks):
                chunk = encoded[
                    i * BLOCK_SIZE:(i + 1) * BLOCK_SIZE
                ]
                f.seek(META_SIZE + block * BLOCK_SIZE)
                f.write(chunk)
                f.write(b"\0" * (BLOCK_SIZE - len(chunk)))

        inode_id = (
            old["id"] if old
            else self.meta["next_inode"]
        )

        self.meta["inodes"][path] = {
            "id": inode_id,
            "type": "file",
            "size": len(encoded),
            "blocks": blocks
        }

        if not old:
            self.meta["next_inode"] += 1

        self.save()

    def read(self, path):
        inode = self.get(path)

        if inode["type"] != "file":
            raise IsADirectoryError(path)

        result = bytearray()

        with open(self.path, "rb") as f:
            for block in inode["blocks"]:
                f.seek(META_SIZE + block * BLOCK_SIZE)
                result.extend(f.read(BLOCK_SIZE))

        return bytes(result[:inode["size"]]).decode("utf-8")

    def ls(self, path="/"):
        path = self.normalize(path)
        inode = self.get(path)

        if inode["type"] != "dir":
            raise NotADirectoryError(path)

        prefix = "/" if path == "/" else path + "/"
        result = []

        for item in self.meta["inodes"]:
            if item == path or not item.startswith(prefix):
                continue

            relative = item[len(prefix):]

            if "/" not in relative:
                result.append(item)

        return sorted(result)

    def delete(self, path):
        path = self.normalize(path)

        if path == "/":
            raise ValueError("Root tidak boleh dihapus.")

        self.get(path)

        targets = [
            p for p in self.meta["inodes"]
            if p == path or p.startswith(path + "/")
        ]

        for p in targets:
            del self.meta["inodes"][p]

        self.save()
    def copy_name(self, source, folder):
        """Membuat path tujuan dengan akhiran (copy) yang belum dipakai."""
        name = self.name(source)
        extension = ""

        # Ekstensi hanya dipisah untuk file, bukan folder
        if self.get(source)["type"] == "file":
            name, extension = os.path.splitext(name)

        # Supaya tidak jadi "hello (copy) (copy)"
        name = re.sub(r" \(copy(?: \d+)?\)$", "", name)

        number = 1
        while True:
            label = " (copy)" if number == 1 else f" (copy {number})"
            destination = self.normalize(
                folder + "/" + name + label + extension
            )

            if not self.exists(destination):
                return destination

            number += 1
    def copy(self, source, destination):
        source = self.normalize(source)
        destination = self.normalize(destination)

        if source == "/":
            raise ValueError("Root tidak bisa disalin.")

        self.get(source)

        if self.exists(destination):
            raise FileExistsError(destination)

        self.check_parent(destination)

        if destination.startswith(source + "/"):
            raise ValueError("Tidak bisa menyalin folder ke dalam dirinya.")

        targets = sorted(
            [p for p in self.meta["inodes"]
             if p == source or p.startswith(source + "/")],
            key=len
        )

        # Siapkan seluruh konten sebelum mengubah metadata
        copies = []
        for old_path in targets:
            new_path = destination + old_path[len(source):]
            inode = self.get(old_path)

            if inode["type"] == "dir":
                copies.append((new_path, "dir", None))
            else:
                copies.append((new_path, "file", self.read(old_path)))

        for new_path, kind, content in copies:
            if kind == "dir":
                self.meta["inodes"][new_path] = {
                    "id": self.meta["next_inode"],
                    "type": "dir",
                    "parent": self.parent(new_path)
                }
                self.meta["next_inode"] += 1
            else:
                # write() menyimpan perubahan metadata juga
                self.write(new_path, content)

        self.save()

    def move(self, source, destination):
        source = self.normalize(source)
        destination = self.normalize(destination)

        if source == "/" or destination == "/":
            raise ValueError("Operasi root tidak diizinkan.")

        self.get(source)

        if self.exists(destination):
            raise FileExistsError(destination)

        self.check_parent(destination)

        if destination.startswith(source + "/"):
            raise ValueError("Tidak bisa memindahkan folder ke dalam dirinya.")

        targets = sorted(
            [p for p in self.meta["inodes"]
             if p == source or p.startswith(source + "/")],
            key=len
        )

        mapping = {
            p: destination + p[len(source):]
            for p in targets
        }

        for new_path in mapping.values():
            if new_path in self.meta["inodes"] and new_path not in targets:
                raise FileExistsError(new_path)

        for old_path in reversed(targets):
            inode = self.meta["inodes"].pop(old_path)
            self.meta["inodes"][mapping[old_path]] = inode

        for new_path in mapping.values():
            inode = self.meta["inodes"][new_path]
            if inode["type"] == "dir":
                inode["parent"] = self.parent(new_path)

        self.save()

    def stat(self):
        self.check()

        inodes = self.meta["inodes"]
        used_blocks = sum(
            len(i["blocks"])
            for i in inodes.values()
            if i["type"] == "file"
        )

        used_bytes = used_blocks * BLOCK_SIZE
        free_blocks = self.meta["block_count"] - used_blocks

        return {
            "disk": self.disk_size,
            "block_size": BLOCK_SIZE,
            "total_blocks": self.meta["block_count"],
            "used_blocks": used_blocks,
            "free_blocks": free_blocks,
            "used_bytes": used_bytes,
            "free_bytes": free_blocks * BLOCK_SIZE,
            "inode_count": len(inodes),
            "file_count": sum(
                1 for i in inodes.values()
                if i["type"] == "file"
            ),
            "folder_count": sum(
                1 for i in inodes.values()
                if i["type"] == "dir"
            )
        }


# ==========================================
# GUI APPLICATION
# ==========================================

class VFSApp:
    def __init__(self, root):
        self.root = root
        self.root.title("Virtual File System Manager")
        self.root.geometry("950x620")
        self.root.minsize(750, 500)

        self.disk = VirtualDisk()
        self.current_path = "/"

        self.build_ui()
    def ls_item(self):
        """Menampilkan isi satu folder (tanpa subfolder), seperti ls -l."""
        if not self.require_disk():
            return

        path = self.selected_path()

        try:
            # Kalau yang dipilih file, tampilkan folder induknya
            if self.disk.get(path)["type"] != "dir":
                path = self.disk.parent(path)

            items = self.disk.ls(path)
        except Exception as e:
            messagebox.showerror("Ls Error", str(e))
            return

        window = tk.Toplevel(self.root)
        window.title("Ls - " + path)
        window.geometry("560x360")
        window.minsize(420, 260)
        window.transient(self.root)

        ttk.Label(
            window, text="Isi folder: " + path, padding=8
        ).pack(fill="x")

        frame = ttk.Frame(window, padding=(8, 0, 8, 5))
        frame.pack(fill="both", expand=True)

        table = ttk.Treeview(
            frame,
            columns=("name", "type", "size", "inode"),
            show="headings",
            selectmode="browse"
        )
        scrollbar = ttk.Scrollbar(
            frame, orient="vertical", command=table.yview
        )
        table.configure(yscrollcommand=scrollbar.set)

        table.heading("name", text="Name")
        table.heading("type", text="Type")
        table.heading("size", text="Size")
        table.heading("inode", text="Inode")

        table.column("name", width=240)
        table.column("type", width=90)
        table.column("size", width=100, anchor="e")
        table.column("inode", width=80, anchor="e")

        table.pack(side="left", fill="both", expand=True)
        scrollbar.pack(side="right", fill="y")

        # Folder ditampilkan dulu, baru file
        items.sort(
            key=lambda p: (
                self.disk.get(p)["type"] != "dir",
                self.disk.name(p).lower()
            )
        )

        for item in items:
            inode = self.disk.get(item)
            name = self.disk.name(item)

            if inode["type"] == "dir":
                table.insert(
                    "", "end",
                    values=("📁 " + name, "Folder", "-", inode["id"])
                )
            else:
                table.insert(
                    "", "end",
                    values=(
                        "📄 " + name, "File",
                        str(inode["size"]) + " B", inode["id"]
                    )
                )

        summary = (
            f"{len(items)} item" if items else "Folder kosong"
        )
        ttk.Label(window, text=summary, padding=8).pack(fill="x")

        ttk.Button(
            window, text="Close", command=window.destroy
        ).pack(pady=(0, 8))

        self.status.set("Ls: " + path)
    def build_ui(self):
        # Header
        header = ttk.Frame(self.root, padding=12)
        header.pack(fill="x")

        ttk.Label(
            header,
            text="VIRTUAL FILE SYSTEM",
            font=("Segoe UI", 17, "bold")
        ).pack(side="left")

        self.disk_label = ttk.Label(
            header, text="No Disk Mounted"
        )
        self.disk_label.pack(side="right")

        # Disk controls
        toolbar = ttk.Frame(self.root, padding=8)
        toolbar.pack(fill="x")

        ttk.Button(
            toolbar, text="Format / New Disk",
            command=self.new_disk
        ).pack(side="left", padx=3)

        ttk.Button(
            toolbar, text="Open Disk",
            command=self.open_disk
        ).pack(side="left", padx=3)

        ttk.Button(
            toolbar, text="Disk Info",
            command=self.show_stat
        ).pack(side="left", padx=3)

        # Main area
        main = ttk.Frame(self.root, padding=10)
        main.pack(fill="both", expand=True)

        # Path bar
        path_frame = ttk.Frame(main)
        path_frame.pack(fill="x", pady=5)

        ttk.Label(path_frame, text="Path:").pack(side="left")

        self.path_var = tk.StringVar(value="/")
        ttk.Entry(
            path_frame, textvariable=self.path_var
        ).pack(side="left", fill="x", expand=True, padx=5)

        ttk.Button(
            path_frame, text="Go",
            command=self.go_path
        ).pack(side="left")

        # Tree view
        columns = ("type", "size", "inode", "path")
        self.tree = ttk.Treeview(
            main, columns=columns, 
            displaycolumns=("type", "size", "inode"),
            show="tree headings",
            selectmode="browse"
        )

        self.tree.heading("#0", text="Name")
        self.tree.heading("type", text="Type")
        self.tree.heading("size", text="Size")
        self.tree.heading("inode", text="Inode")

        self.tree.column("#0", width=380)
        self.tree.column("type", width=100)
        self.tree.column("size", width=120)
        self.tree.column("inode", width=100)

        self.tree.pack(fill="both", expand=True)
        self.tree.bind("<Double-1>", self.open_selected)

        # Action buttons
        actions = ttk.Frame(main, padding=(0, 10))
        actions.pack(fill="x")

        buttons = [
            ("Mkdir", self.mkdir),
            ("Create / Write", self.create_file),
            ("Read / Cat", self.read_file),
            ("Delete / Rm", self.delete_item),
            ("Copy", self.copy_item),
            ("Move", self.move_item),
            ("Ls", self.ls_item),
            ("Refresh", self.refresh)
        ]

        for label, command in buttons:
            ttk.Button(
                actions, text=label, command=command
            ).pack(side="left", padx=3, expand=True, fill="x")

        self.status = tk.StringVar(value="Ready")
        ttk.Label(
            self.root, textvariable=self.status,
            relief="sunken", anchor="w", padding=6
        ).pack(fill="x", side="bottom")

    def require_disk(self):
        if self.disk.meta is None:
            messagebox.showwarning(
                "VFS", "Buat atau buka disk terlebih dahulu."
            )
            return False
        return True

    def new_disk(self):
        path = filedialog.asksaveasfilename(
            defaultextension=".vfs",
            filetypes=[("Virtual Disk", "*.vfs")]
        )

        if not path:
            return

        mb = simpledialog.askinteger(
            "Format Disk",
            "Ukuran disk dalam MB:",
            initialvalue=10,
            minvalue=1,
            maxvalue=1024
        )

        if mb is None:
            return

        try:
            self.disk.format(path, mb * 1024 * 1024)
            self.current_path = "/"
            self.disk_label.config(text=os.path.basename(path))
            self.refresh()
            self.status.set("Disk berhasil diformat.")
        except Exception as e:
            messagebox.showerror("Format Error", str(e))

    def open_disk(self):
        path = filedialog.askopenfilename(
            filetypes=[("Virtual Disk", "*.vfs")]
        )

        if not path:
            return

        try:
            self.disk.mount(path)
            self.current_path = "/"
            self.disk_label.config(text=os.path.basename(path))
            self.refresh()
            self.status.set("Disk berhasil dimount.")
        except Exception as e:
            messagebox.showerror("Mount Error", str(e))

    def selected_path(self):
        selected = self.tree.selection()

        if not selected:
            return self.current_path

        return self.tree.item(selected[0], "values")[3]

    def refresh(self):
        if not self.require_disk():
            return

        self.tree.delete(*self.tree.get_children())

        def add_folder(path, parent=""):
            for child in self.disk.ls(path):
                inode = self.disk.get(child)
                name = self.disk.name(child)

                if inode["type"] == "dir":
                    node = self.tree.insert(
                        parent, "end", text="📁 " + name,
                        values=("Folder", "-", inode["id"], child)
                    )
                    add_folder(child, node)
                else:
                    self.tree.insert(
                        parent, "end", text="📄 " + name,
                        values=(
                            "File",
                            str(inode["size"]) + " B",
                            inode["id"],
                            child
                        )
                    )

        root_inode = self.disk.get("/")
        root_node = self.tree.insert(
            "", "end", text="💽 ROOT (/)",
            values=("Directory", "-", root_inode["id"], "/")
        )

        add_folder("/", root_node)
        self.tree.item(root_node, open=True)

        self.path_var.set(self.current_path)
        self.status.set("Filesystem refreshed.")

    def go_path(self):
        if not self.require_disk():
            return

        path = self.disk.normalize(self.path_var.get())

        try:
            if self.disk.get(path)["type"] != "dir":
                raise NotADirectoryError(path)

            self.current_path = path
            self.refresh()
        except Exception as e:
            messagebox.showerror("Path Error", str(e))

    def ask_new_path(self, title, prompt):
        """Meminta nama sampai dapat yang belum dipakai, atau dibatalkan."""
        name = ""

        while True:
            name = simpledialog.askstring(title, prompt, initialvalue=name)

            if not name:
                return None

            path = self.disk.normalize(self.current_path + "/" + name)

            if not self.disk.exists(path):
                return path

            messagebox.showerror(
                title,
                f'nama "{name}" sudah digunakan di dalam folder\n'
                "Silakan pilih nama lain."
            )

    def mkdir(self):
        if not self.require_disk():
            return

        path = self.ask_new_path("Mkdir", "Nama folder:")

        if path is None:
            return

        try:
            self.disk.mkdir(path)
            self.refresh()
            self.status.set("Folder dibuat: " + path)
        except Exception as e:
            messagebox.showerror("Mkdir Error", str(e))

    def create_file(self):
        if not self.require_disk():
            return

        path = self.ask_new_path("Create File", "Nama file:")

        if path is None:
            return

        self.edit_file(path, "")

    def read_file(self):
        if not self.require_disk():
            return

        path = self.selected_path()

        try:
            content = self.disk.read(path)
            self.edit_file(path, content, readonly=True)
        except Exception as e:
            messagebox.showerror("Read Error", str(e))

    def edit_file(self, path, content, readonly=False):
        window = tk.Toplevel(self.root)
        window.title("Read File - " + path if readonly else "Write File - " + path)
        window.geometry("650x450")

        ttk.Label(
            window, text=path, padding=8
        ).pack(fill="x")

        editor = tk.Text(
            window, wrap="word",
            font=("Consolas", 11)
        )
        editor.pack(fill="both", expand=True, padx=8, pady=5)
        editor.insert("1.0", content)

        if readonly:
            editor.config(state="disabled")
        else:
            def save_file():
                try:
                    self.disk.write(
                        path, editor.get("1.0", "end-1c")
                    )
                    self.refresh()
                    window.destroy()
                    self.status.set("File berhasil disimpan.")
                except Exception as e:
                    messagebox.showerror("Write Error", str(e))

            ttk.Button(
                window, text="Save",
                command=save_file
            ).pack(pady=8)

    def delete_item(self):
        if not self.require_disk():
            return

        path = self.selected_path()

        if path == "/":
            messagebox.showerror("Error", "Root tidak dapat dihapus.")
            return

        if messagebox.askyesno(
            "Delete", "Hapus " + path + " beserta isinya?"
        ):
            try:
                self.disk.delete(path)
                self.refresh()
                self.status.set("Item berhasil dihapus.")
            except Exception as e:
                messagebox.showerror("Delete Error", str(e))

    def choose_destination_folder(self, title="Select Destination Folder"):
        """Menampilkan dialog untuk memilih folder tujuan di dalam VFS."""
        if not self.require_disk():
            return None

        dialog = tk.Toplevel(self.root)
        dialog.title(title)
        dialog.geometry("420x460")
        dialog.minsize(340, 360)
        dialog.transient(self.root)
        dialog.grab_set()

        ttk.Label(
            dialog,
            text="Pilih folder tujuan:",
            padding=(10, 10, 10, 5)
        ).pack(fill="x")

        tree_frame = ttk.Frame(dialog, padding=(10, 0, 10, 5))
        tree_frame.pack(fill="both", expand=True)

        folder_tree = ttk.Treeview(
            tree_frame,
            columns=("path",),
            displaycolumns=(),
            show="tree",
            selectmode="browse"
        )
        scrollbar = ttk.Scrollbar(
            tree_frame, orient="vertical", command=folder_tree.yview
        )
        folder_tree.configure(yscrollcommand=scrollbar.set)

        folder_tree.pack(side="left", fill="both", expand=True)
        scrollbar.pack(side="right", fill="y")

        # Simpan path sebagai iid agar pilihan selalu merujuk ke path VFS.
        def add_folders(parent_path, parent_node=""):
            for child_path in self.disk.ls(parent_path):
                inode = self.disk.get(child_path)

                # Dialog hanya menampilkan folder, bukan file.
                if inode["type"] != "dir":
                    continue

                node = folder_tree.insert(
                    parent_node,
                    "end",
                    iid=child_path,
                    text="📁 " + self.disk.name(child_path)
                )
                add_folders(child_path, node)

        root_node = folder_tree.insert(
            "",
            "end",
            iid="/",
            text="💽 ROOT (/)"
        )
        add_folders("/", root_node)
        folder_tree.item(root_node, open=True)

        # Coba buka jalur folder saat ini agar lokasi lebih mudah ditemukan.
        current = self.disk.normalize(self.current_path)
        parts = current.strip("/").split("/") if current != "/" else []
        walking_path = ""
        for part in parts:
            walking_path += "/" + part
            if folder_tree.exists(walking_path):
                parent_path = self.disk.parent(walking_path)
                if parent_path and folder_tree.exists(parent_path):
                    folder_tree.item(parent_path, open=True)

        if folder_tree.exists(current):
            folder_tree.selection_set(current)
            folder_tree.focus(current)
            folder_tree.see(current)
        else:
            folder_tree.selection_set("/")
            folder_tree.focus("/")

        result = {"path": None}

        def confirm():
            selection = folder_tree.selection()
            if not selection:
                messagebox.showwarning(
                    "Destination", "Pilih folder tujuan terlebih dahulu.",
                    parent=dialog
                )
                return

            result["path"] = selection[0] # type: ignore
            dialog.destroy()

        def cancel():
            dialog.destroy()

        button_frame = ttk.Frame(dialog, padding=10)
        button_frame.pack(fill="x")

        ttk.Button(
            button_frame, text="Cancel", command=cancel
        ).pack(side="right", padx=(5, 0))

        ttk.Button(
            button_frame, text="Select Folder", command=confirm
        ).pack(side="right")

        folder_tree.bind("<Double-1>", lambda event: confirm())
        dialog.protocol("WM_DELETE_WINDOW", cancel)

        self.root.wait_window(dialog)
        return result["path"]

    def copy_item(self):
        if not self.require_disk():
            return

        source = self.selected_path()

        if source == "/":
            messagebox.showerror("Copy Error", "Root tidak bisa disalin.")
            return

        try:
            destination_folder = self.choose_destination_folder("Copy To")
            if destination_folder is None:
                return

            destination = self.disk.copy_name(source, destination_folder)

            self.disk.copy(source, destination)
            self.refresh()
            self.status.set("Copy berhasil: " + destination)
        except Exception as e:
            messagebox.showerror("Copy Error", str(e))

    def move_item(self):
        if not self.require_disk():
            return

        source = self.selected_path()

        if source == "/":
            messagebox.showerror("Move Error", "Root tidak bisa dipindahkan.")
            return

        try:
            # Pilih folder tujuan, nama item sumber dipertahankan otomatis.
            destination_folder = self.choose_destination_folder("Move To")
            if destination_folder is None:
                return

            destination = self.disk.normalize(
                destination_folder + "/" + self.disk.name(source)
            )

            if destination == source:
                messagebox.showinfo(
                    "Move", "Item sudah berada di folder tujuan."
                )
                return

            self.disk.move(source, destination)
            self.current_path = self.disk.normalize(
                self.current_path
            )
            self.refresh()
            self.status.set("Move berhasil: " + destination)
        except Exception as e:
            messagebox.showerror("Move Error", str(e))

    def open_selected(self, event=None):
        if not self.require_disk():
            return

        path = self.selected_path()

        try:
            inode = self.disk.get(path)

            if inode["type"] == "dir":
                self.current_path = path
                self.refresh()
            else:
                self.read_file()
        except Exception as e:
            messagebox.showerror("Open Error", str(e))

    def show_stat(self):
        if not self.require_disk():
            return

        s = self.disk.stat()

        info = (
            "VIRTUAL DISK INFORMATION\n"
            "========================\n\n"
            f"Disk Size       : {s['disk'] / 1024 / 1024:.2f} MB\n"
            f"Block Size      : {s['block_size']} Bytes\n"
            f"Total Blocks    : {s['total_blocks']}\n"
            f"Used Blocks     : {s['used_blocks']}\n"
            f"Free Blocks     : {s['free_blocks']}\n\n"
            f"Used Space      : {s['used_bytes']} Bytes\n"
            f"Free Space      : {s['free_bytes']} Bytes\n\n"
            f"Total Inodes    : {s['inode_count']}\n"
            f"Files           : {s['file_count']}\n"
            f"Folders         : {s['folder_count']}\n"
        )

        messagebox.showinfo("Disk Information / Stat", info)


# ==========================================
# MAIN
# ==========================================

if __name__ == "__main__":
    root = tk.Tk()
    app = VFSApp(root)
    root.mainloop()
