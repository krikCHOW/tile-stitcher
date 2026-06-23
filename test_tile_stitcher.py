import tempfile
import unittest
from pathlib import Path

from PIL import Image

from tile_stitcher_gui import StitchOptions, is_source_image, stitch_folder


class OutputNamingTests(unittest.TestCase):
    def test_outputs_use_product_code_with_compression_label_only(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            product_dir = root / "ABC123"
            product_dir.mkdir()
            for index in range(4):
                image = Image.new("RGB", (12, 8), (80 + index, 90, 100))
                image.save(product_dir / f"ABC123 {index + 1:02d}.jpg")

            options = StitchOptions(
                root_dir=root,
                output_dir=None,
                rows=2,
                cols=2,
                auto_layout=True,
                seam_px=1,
                seam_color_mode="white",
                landscape=True,
                align_mode="crop_or_pad",
                optimize_texture=False,
                save_png=True,
                save_jpg=True,
                save_compressed_jpg=True,
                recursive=False,
            )

            outputs = stitch_folder(product_dir, options)

            self.assertEqual(
                sorted(path.name for path in outputs),
                ["ABC123_压缩.jpg", "ABC123_未压缩.jpg", "ABC123_未压缩.png"],
            )

    def test_generated_outputs_are_not_treated_as_source_images(self) -> None:
        self.assertFalse(is_source_image(Path("ABC123_压缩.jpg")))
        self.assertFalse(is_source_image(Path("ABC123_未压缩.png")))


if __name__ == "__main__":
    unittest.main()
