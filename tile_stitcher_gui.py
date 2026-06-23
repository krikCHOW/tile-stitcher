from __future__ import annotations

import re
import threading
import math
from io import BytesIO
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from tkinter import (
    BOTH,
    END,
    LEFT,
    RIGHT,
    X,
    BooleanVar,
    Button,
    Checkbutton,
    Entry,
    Frame,
    IntVar,
    Label,
    LabelFrame,
    Radiobutton,
    StringVar,
    Tk,
    filedialog,
    messagebox,
)
from tkinter.scrolledtext import ScrolledText

try:
    from PIL import Image
except ImportError:  # pragma: no cover - shown in GUI at runtime.
    Image = None


IMAGE_EXTENSIONS = {".jpg", ".jpeg", ".png", ".bmp", ".tif", ".tiff", ".webp"}
OUTPUT_MARKERS = ("_stitched_", "_3x2_", "_aligned_", "_landscape_")


def natural_key(path: Path) -> list[object]:
    parts = re.split(r"(\d+)", path.stem.lower())
    return [int(part) if part.isdigit() else part for part in parts]


def is_source_image(path: Path) -> bool:
    if path.suffix.lower() not in IMAGE_EXTENSIONS:
        return False
    lower_name = path.name.lower()
    return not any(marker in lower_name for marker in OUTPUT_MARKERS)


def numbered_group_key(path: Path) -> tuple[str, int] | None:
    match = re.match(r"^(.*?)[_-](\d+)$", path.stem)
    if not match:
        return None
    return match.group(1).lower(), int(match.group(2))


def select_image_paths(folder: Path, needed: int | None) -> list[Path]:
    image_paths = [path for path in folder.iterdir() if path.is_file() and is_source_image(path)]
    sorted_images = sorted(image_paths, key=natural_key)
    if needed is None:
        return sorted_images
    return sorted_images[:needed]


@dataclass(frozen=True)
class StitchOptions:
    root_dir: Path
    output_dir: Path | None
    rows: int
    cols: int
    auto_layout: bool
    seam_px: int
    seam_color_mode: str
    landscape: bool
    align_mode: str
    save_png: bool
    save_jpg: bool
    save_compressed_jpg: bool
    recursive: bool


def average_luminance(images: list[Image.Image]) -> float:
    total = 0.0
    count = 0
    for image in images:
        sample = image.convert("L")
        sample.thumbnail((128, 128))
        pixels = list(sample.getdata())
        if pixels:
            total += sum(pixels)
            count += len(pixels)
    return total / count if count else 0.0


def resolve_seam_color(mode: str, images: list[Image.Image]) -> tuple[str, str]:
    if mode == "white":
        return "white", "white"
    if mode == "black":
        return "black", "black"

    luminance = average_luminance(images)
    if luminance >= 150:
        return "black", f"auto black, luminance {luminance:.1f}"
    return "white", f"auto white, luminance {luminance:.1f}"


def centered_crop_or_pad(image: Image.Image, width: int, height: int, fill: str) -> Image.Image:
    if image.width >= width and image.height >= height:
        left = (image.width - width) // 2
        top = (image.height - height) // 2
        return image.crop((left, top, left + width, top + height))

    canvas = Image.new("RGB", (width, height), fill)
    x = (width - image.width) // 2
    y = (height - image.height) // 2
    canvas.paste(image, (x, y))
    return canvas


def normalize_orientation(image: Image.Image, landscape: bool) -> Image.Image:
    if landscape and image.height > image.width:
        return image.rotate(90, expand=True)
    if not landscape and image.width > image.height:
        return image.rotate(90, expand=True)
    return image


def choose_common_size(images: list[Image.Image], landscape: bool) -> tuple[int, int, str]:
    normalized_sizes = []
    for image in images:
        width, height = image.size
        if landscape and height > width:
            width, height = height, width
        elif not landscape and width > height:
            width, height = height, width
        normalized_sizes.append((width, height))

    counts = Counter(normalized_sizes)
    most_common_count = max(counts.values())
    most_common_sizes = [size for size, count in counts.items() if count == most_common_count]
    if most_common_count > 1:
        width, height = max(most_common_sizes, key=lambda size: (size[0] * size[1], size[0], size[1]))
        return width, height, f"mode size {width}x{height}, count {most_common_count}"

    sorted_sizes = sorted(normalized_sizes, key=lambda size: (size[0] * size[1], size[0], size[1]))
    index = len(sorted_sizes) // 2
    width, height = sorted_sizes[index]
    return width, height, f"upper median size {width}x{height}"


def is_prime(value: int) -> bool:
    if value < 2:
        return False
    if value == 2:
        return True
    if value % 2 == 0:
        return False
    factor = 3
    while factor * factor <= value:
        if value % factor == 0:
            return False
        factor += 2
    return True


def choose_auto_layout(count: int, tile_w: int, tile_h: int, seam_px: int) -> tuple[int, int, str]:
    if is_prime(count):
        rows = count
        cols = 1
        out_w = cols * tile_w + (cols + 1) * seam_px
        out_h = rows * tile_h + (rows + 1) * seam_px
        return rows, cols, f"auto prime layout {rows}x{cols}, images {count}, output {out_w}x{out_h}"

    best: tuple[tuple[float, int, float, int, int], int, int] | None = None
    for rows in range(1, count + 1):
        cols = (count + rows - 1) // rows
        empty = rows * cols - count
        out_w = cols * tile_w + (cols + 1) * seam_px
        out_h = rows * tile_h + (rows + 1) * seam_px
        ratio = out_w / out_h
        ratio_error = abs(math.log(ratio))
        grid_spread = abs(cols - rows)
        # Empty cells are visually obvious, so they get a modest penalty.
        # This still allows 2x3 for five images, but keeps six 2:1 tiles at 3x2.
        score = (round(ratio_error, 8) + empty * 0.25, empty, grid_spread, ratio_error, rows * cols)
        if best is None or score < best[0]:
            best = (score, rows, cols)

    assert best is not None
    rows = best[1]
    cols = best[2]
    out_w = cols * tile_w + (cols + 1) * seam_px
    out_h = rows * tile_h + (rows + 1) * seam_px
    return rows, cols, f"auto layout {rows}x{cols}, cells {rows * cols}, images {count}, output {out_w}x{out_h}"


def output_base_name(folder: Path, rows: int, cols: int, options: StitchOptions, tile_w: int, tile_h: int) -> str:
    orient = "landscape" if options.landscape else "portrait"
    return f"{folder.name}_stitched_{rows}x{cols}_{orient}_{tile_w}x{tile_h}_{options.seam_px}px"


def save_compressed_jpg(image: Image.Image, out_path: Path, target_bytes: int = 1_000_000) -> tuple[int, int, int]:
    attempts = []
    for subsampling, min_quality in ((0, 88), (1, 85), (2, 82)):
        low = min_quality
        high = 95
        best_data: bytes | None = None
        best_quality = high
        while low <= high:
            quality = (low + high) // 2
            buffer = BytesIO()
            image.save(buffer, format="JPEG", quality=quality, optimize=True, progressive=True, subsampling=subsampling)
            data = buffer.getvalue()
            attempts.append((len(data), quality, subsampling, data))
            if len(data) <= target_bytes:
                best_data = data
                best_quality = quality
                low = quality + 1
            else:
                high = quality - 1
        if best_data is not None:
            out_path.write_bytes(best_data)
            return len(best_data), best_quality, subsampling

    # Preserve visual quality over hitting 1 MB exactly when the image is too detailed.
    size, quality, subsampling, data = min(attempts, key=lambda item: (abs(item[0] - target_bytes), -item[1]))
    out_path.write_bytes(data)
    return size, quality, subsampling


def collect_material_folders(root_dir: Path, recursive: bool) -> list[Path]:
    if recursive:
        folders = [folder for folder in root_dir.rglob("*") if folder.is_dir()]
    else:
        folders = [folder for folder in root_dir.iterdir() if folder.is_dir()]

    if any(is_source_image(path) for path in root_dir.iterdir() if path.is_file()):
        folders.insert(0, root_dir)

    result = []
    for folder in folders:
        try:
            if any(is_source_image(path) for path in folder.iterdir() if path.is_file()):
                result.append(folder)
        except OSError:
            continue
    return result


def stitch_folder(folder: Path, options: StitchOptions) -> list[Path]:
    needed = None if options.auto_layout else options.rows * options.cols
    image_paths = select_image_paths(folder, needed)
    if not image_paths:
        raise ValueError("no source images found")
    if needed is not None and len(image_paths) < needed:
        raise ValueError(f"need {needed} images, found {len(image_paths)}")

    opened: list[Image.Image] = []
    try:
        for path in image_paths:
            opened.append(Image.open(path).convert("RGB"))

        seam_color, seam_label = resolve_seam_color(options.seam_color_mode, opened)
        auto_w, auto_h, size_label = choose_common_size(opened, options.landscape)

        prepared = []
        for image in opened:
            aligned = normalize_orientation(image, options.landscape)
            if options.align_mode == "crop_or_pad":
                aligned = centered_crop_or_pad(aligned, auto_w, auto_h, seam_color)
            else:
                aligned = aligned.resize((auto_w, auto_h), Image.Resampling.LANCZOS)
            prepared.append(aligned)

        tile_w = prepared[0].width
        tile_h = prepared[0].height
        if options.auto_layout:
            rows, cols, layout_label = choose_auto_layout(len(prepared), tile_w, tile_h, options.seam_px)
        else:
            rows, cols = options.rows, options.cols
            layout_label = f"manual layout {rows}x{cols}, images {len(prepared)}"

        out_w = cols * tile_w + (cols + 1) * options.seam_px
        out_h = rows * tile_h + (rows + 1) * options.seam_px
        canvas = Image.new("RGB", (out_w, out_h), seam_color)

        for index, image in enumerate(prepared):
            x = options.seam_px + (index % cols) * (tile_w + options.seam_px)
            y = options.seam_px + (index // cols) * (tile_h + options.seam_px)
            canvas.paste(image, (x, y))

        base_out_dir = options.output_dir or folder
        uncompressed_dir = base_out_dir / "未压缩"
        compressed_dir = base_out_dir / "压缩"
        if options.save_png or options.save_jpg:
            uncompressed_dir.mkdir(parents=True, exist_ok=True)
        if options.save_compressed_jpg:
            compressed_dir.mkdir(parents=True, exist_ok=True)
        base_name = output_base_name(folder, rows, cols, options, tile_w, tile_h)
        outputs: list[Path] = []
        if options.save_png:
            out_path = uncompressed_dir / f"{base_name}.png"
            canvas.save(out_path)
            outputs.append(out_path)
        if options.save_jpg:
            out_path = uncompressed_dir / f"{base_name}.jpg"
            canvas.save(out_path, quality=100, subsampling=0)
            outputs.append(out_path)
        if options.save_compressed_jpg:
            out_path = compressed_dir / f"{base_name}_compressed_1MB.jpg"
            compressed_size, compressed_quality, compressed_subsampling = save_compressed_jpg(canvas, out_path)
            outputs.append(out_path)
        else:
            compressed_size = 0
            compressed_quality = 0
            compressed_subsampling = 0

        for path in outputs:
            path.with_suffix(path.suffix + ".txt").write_text(
                "\n".join(
                    [
                        f"source_folder={folder}",
                        f"images={','.join(path.name for path in image_paths)}",
                        f"tile_size={tile_w}x{tile_h}",
                        f"output_size={canvas.width}x{canvas.height}",
                        f"layout={layout_label}",
                        f"size_rule={size_label}",
                        f"seam={options.seam_px}px exact_grid {seam_label}",
                        f"compressed_jpg={compressed_size} bytes, quality {compressed_quality}, subsampling {compressed_subsampling}",
                    ]
                ),
                encoding="utf-8",
            )
        return outputs
    finally:
        for image in opened:
            image.close()


class TileStitcherApp:
    def __init__(self) -> None:
        self.root = Tk()
        self.root.title("Tile Stitcher - 瓷砖拼图工具")
        self.root.geometry("820x640")
        self.root.minsize(760, 600)

        self.input_dir = StringVar()
        self.output_dir = StringVar()
        self.rows = IntVar(value=3)
        self.cols = IntVar(value=2)
        self.auto_layout = BooleanVar(value=True)
        self.seam_px = IntVar(value=1)
        self.seam_color = StringVar(value="auto")
        self.align_mode = StringVar(value="crop_or_pad")
        self.landscape = BooleanVar(value=True)
        self.save_png = BooleanVar(value=True)
        self.save_jpg = BooleanVar(value=True)
        self.save_compressed_jpg = BooleanVar(value=True)
        self.recursive = BooleanVar(value=False)

        self.run_button: Button | None = None
        self.log: ScrolledText | None = None
        self._build_ui()

    def _build_ui(self) -> None:
        outer = Frame(self.root, padx=14, pady=12)
        outer.pack(fill=BOTH, expand=True)

        self._folder_row(outer, "总文件夹", self.input_dir, self.pick_input).pack(fill=X, pady=4)
        self._folder_row(outer, "输出文件夹", self.output_dir, self.pick_output).pack(fill=X, pady=4)

        layout_box = LabelFrame(outer, text="拼合设置", padx=10, pady=8)
        layout_box.pack(fill=X, pady=10)

        self._number_entry(layout_box, "行", self.rows).grid(row=0, column=0, sticky="w", padx=(0, 18))
        self._number_entry(layout_box, "列", self.cols).grid(row=0, column=1, sticky="w", padx=(0, 18))
        self._number_entry(layout_box, "拼缝 px", self.seam_px).grid(row=0, column=2, sticky="w")

        Checkbutton(layout_box, text="自动行列（尽量接近正方形）", variable=self.auto_layout).grid(row=1, column=0, columnspan=2, sticky="w", pady=(8, 0))
        Checkbutton(layout_box, text="长边横向", variable=self.landscape).grid(row=2, column=0, sticky="w", pady=(8, 0))
        Checkbutton(layout_box, text="包含更深层子文件夹", variable=self.recursive).grid(row=2, column=1, sticky="w", pady=(8, 0))

        color_box = LabelFrame(outer, text="拼缝颜色", padx=10, pady=8)
        color_box.pack(fill=X, pady=4)
        for label, value in (("自动：浅色黑缝，深色白缝", "auto"), ("白色", "white"), ("黑色", "black")):
            Radiobutton(color_box, text=label, variable=self.seam_color, value=value).pack(side=LEFT, padx=(0, 18))

        align_box = LabelFrame(outer, text="尺寸调整方式", padx=10, pady=8)
        align_box.pack(fill=X, pady=4)
        Radiobutton(align_box, text="居中裁切/补边到自动规格（推荐）", variable=self.align_mode, value="crop_or_pad").pack(side=LEFT, padx=(0, 18))
        Radiobutton(align_box, text="整体缩放到自动规格", variable=self.align_mode, value="resize").pack(side=LEFT)

        output_box = LabelFrame(outer, text="输出格式", padx=10, pady=8)
        output_box.pack(fill=X, pady=4)
        Checkbutton(output_box, text="PNG", variable=self.save_png).pack(side=LEFT, padx=(0, 18))
        Checkbutton(output_box, text="JPG", variable=self.save_jpg).pack(side=LEFT)
        Checkbutton(output_box, text="压缩 JPG（约 1MB）", variable=self.save_compressed_jpg).pack(side=LEFT, padx=(18, 0))

        button_row = Frame(outer)
        button_row.pack(fill=X, pady=10)
        self.run_button = Button(button_row, text="开始拼合", command=self.start)
        self.run_button.pack(side=RIGHT)

        self.log = ScrolledText(outer, height=18)
        self.log.pack(fill=BOTH, expand=True)
        self.write_log("选择总文件夹后点击“开始拼合”。每个材质子文件夹会优先识别编号图组，例如 _01 到 _06。")
        self.write_log("自动行列会根据图片数量和横版单片比例，选择尽量接近正方形的行列组合。取消勾选则使用手动行/列。")

    def _folder_row(self, parent: Frame, label_text: str, var: StringVar, command) -> Frame:
        row = Frame(parent)
        Label(row, text=label_text, width=10, anchor="w").pack(side=LEFT)
        Entry(row, textvariable=var).pack(side=LEFT, fill=X, expand=True, padx=6)
        Button(row, text="选择", command=command).pack(side=RIGHT)
        return row

    def _number_entry(self, parent: Frame, label_text: str, var: IntVar) -> Frame:
        frame = Frame(parent)
        Label(frame, text=label_text).pack(side=LEFT)
        Entry(frame, textvariable=var, width=7).pack(side=LEFT, padx=(4, 0))
        return frame

    def pick_input(self) -> None:
        folder = filedialog.askdirectory(title="选择包含多个材质文件夹的总文件夹")
        if folder:
            self.input_dir.set(folder)

    def pick_output(self) -> None:
        folder = filedialog.askdirectory(title="选择输出文件夹；留空则输出到各材质文件夹内")
        if folder:
            self.output_dir.set(folder)

    def write_log(self, text: str) -> None:
        if self.log is None:
            return
        self.log.insert(END, text + "\n")
        self.log.see(END)

    def validate_options(self) -> StitchOptions | None:
        if Image is None:
            messagebox.showerror("缺少依赖", "当前 Python 没有安装 Pillow，请先运行：python -m pip install pillow")
            return None

        root_dir = Path(self.input_dir.get().strip())
        if not root_dir.is_dir():
            messagebox.showerror("路径错误", "请选择有效的总文件夹。")
            return None

        output_text = self.output_dir.get().strip()
        output_dir = Path(output_text) if output_text else None

        rows = self.rows.get()
        cols = self.cols.get()
        seam_px = self.seam_px.get()
        if rows <= 0 or cols <= 0:
            messagebox.showerror("参数错误", "行和列必须大于 0。")
            return None
        if seam_px < 0:
            messagebox.showerror("参数错误", "拼缝宽度不能小于 0。")
            return None
        if not self.save_png.get() and not self.save_jpg.get() and not self.save_compressed_jpg.get():
            messagebox.showerror("参数错误", "请至少选择一种输出格式。")
            return None

        return StitchOptions(
            root_dir=root_dir,
            output_dir=output_dir,
            rows=rows,
            cols=cols,
            auto_layout=self.auto_layout.get(),
            seam_px=seam_px,
            seam_color_mode=self.seam_color.get(),
            landscape=self.landscape.get(),
            align_mode=self.align_mode.get(),
            save_png=self.save_png.get(),
            save_jpg=self.save_jpg.get(),
            save_compressed_jpg=self.save_compressed_jpg.get(),
            recursive=self.recursive.get(),
        )

    def start(self) -> None:
        options = self.validate_options()
        if options is None:
            return
        if self.run_button is not None:
            self.run_button.config(state="disabled")
        thread = threading.Thread(target=self.run_batch, args=(options,), daemon=True)
        thread.start()

    def run_batch(self, options: StitchOptions) -> None:
        try:
            folders = collect_material_folders(options.root_dir, options.recursive)
            needed = "全部" if options.auto_layout else str(options.rows * options.cols)
            self.root.after(0, self.write_log, f"找到 {len(folders)} 个包含图片的文件夹；每组使用 {needed} 张。")
            success = 0
            failed = 0
            for folder in folders:
                try:
                    outputs = stitch_folder(folder, options)
                    success += 1
                    names = ", ".join(path.name for path in outputs)
                    self.root.after(0, self.write_log, f"完成：{folder} -> {names}")
                except Exception as exc:  # Keep batch processing alive.
                    failed += 1
                    self.root.after(0, self.write_log, f"跳过：{folder} ({exc})")
            self.root.after(0, self.write_log, f"全部结束：成功 {success}，跳过/失败 {failed}。")
        finally:
            if self.run_button is not None:
                self.root.after(0, lambda: self.run_button.config(state="normal"))

    def run(self) -> None:
        self.root.mainloop()


if __name__ == "__main__":
    TileStitcherApp().run()
