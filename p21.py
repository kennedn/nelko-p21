#!/usr/bin/env python3
import argparse
from pathlib import Path
from typing import Optional
from matplotlib import font_manager

import serial
from PIL import Image, ImageOps, ImageDraw, ImageFont

# Printer / label geometry constants
LABEL_WIDTH_PX = 284
LABEL_HEIGHT_PX = 96
ROTATED_WIDTH_PX = LABEL_HEIGHT_PX      # 96
ROTATED_HEIGHT_PX = LABEL_WIDTH_PX      # 284
BYTES_PER_ROW = ROTATED_WIDTH_PX // 8   # 96 px / 8 = 12 bytes
EXPECTED_BYTES = ROTATED_HEIGHT_PX * BYTES_PER_ROW  # 284 * 12 = 3408

DEFAULT_FONT = "DejaVu Sans:bold"
DEFAULT_FONT_SIZE = 30
DEFAULT_DENSITY = 7
DEFAULT_COPIES = 1
DEFAULT_DEVICE = "/dev/rfcomm0"
VALID_ROTATIONS = (0, 90, 180, 270)


def rotate_label(img: Image.Image, rotation: int) -> Image.Image:
    """Rotate label content clockwise and fit it on a label-sized canvas."""
    if rotation not in VALID_ROTATIONS:
        raise ValueError(f"rotation must be one of {VALID_ROTATIONS}")

    # Pillow uses positive angles for counter-clockwise rotation.
    rotated = img.rotate(-rotation, expand=True, fillcolor=255)
    rotated.thumbnail((LABEL_WIDTH_PX, LABEL_HEIGHT_PX), Image.Resampling.LANCZOS)

    canvas = Image.new(rotated.mode, (LABEL_WIDTH_PX, LABEL_HEIGHT_PX), 255)
    offset = (
        (LABEL_WIDTH_PX - rotated.width) // 2,
        (LABEL_HEIGHT_PX - rotated.height) // 2,
    )
    canvas.paste(rotated, offset)
    return canvas


def pack_for_printer(img: Image.Image, preview: bool = False) -> bytes:
    """Preview a readable label and pack it in the printer's 96x284 orientation."""
    if preview:
        img.show(title="Label preview")

    printer_image = img.rotate(-90, expand=True, fillcolor=255).convert("1")
    bitdata = printer_image.tobytes()
    if len(bitdata) != EXPECTED_BYTES:
        raise ValueError(
            f"expected {EXPECTED_BYTES} bitmap bytes, got {len(bitdata)}"
        )
    return bitdata


def load_image(image_path, preview=False, threshold=180, rotation=0) -> bytes:
    """
    Load an image, rotate it on the label, and return the printer bitmap.
    """
    img = Image.open(image_path)

    # Work in grayscale
    img = ImageOps.grayscale(img)

    img.thumbnail((LABEL_WIDTH_PX, LABEL_HEIGHT_PX), Image.Resampling.LANCZOS)
    img = rotate_label(img, rotation)
    img = img.point(lambda p: 0 if p < threshold else 255, mode="1")
    return pack_for_printer(img, preview)


def render_text_label(text: str, width: int = LABEL_WIDTH_PX, height: int = LABEL_HEIGHT_PX,
    font: str = DEFAULT_FONT, font_size: int = DEFAULT_FONT_SIZE,
    preview: bool = False, rotation: int = 0) -> bytes:
    """
    Render centered text, reducing the font size if needed to avoid clipping.
    """
    if rotation not in VALID_ROTATIONS:
        raise ValueError(f"rotation must be one of {VALID_ROTATIONS}")
    if font_size < 1:
        raise ValueError("font_size must be at least 1")

    # A quarter-turn uses a portrait drawing surface. Drawing onto the final
    # landscape canvas first would clip the text before it was rotated.
    if rotation in (90, 270):
        drawing_width, drawing_height = height, width
    else:
        drawing_width, drawing_height = width, height

    img = Image.new("1", (drawing_width, drawing_height), 1)
    draw = ImageDraw.Draw(img)
    font_path = font_manager.findfont(font)
    padding = 4
    spacing = 4

    # Treat --font-size as the maximum. Find the largest size that leaves a
    # small margin on every side, including for multiline strings.
    for fitted_size in range(font_size, 0, -1):
        fitted_font = ImageFont.truetype(font_path, fitted_size)
        bbox = draw.multiline_textbbox(
            (0, 0), text, font=fitted_font, spacing=spacing, align="center"
        )
        text_w = bbox[2] - bbox[0]
        text_h = bbox[3] - bbox[1]
        if (
            text_w <= drawing_width - (padding * 2)
            and text_h <= drawing_height - (padding * 2)
        ):
            break

    text_w = bbox[2] - bbox[0]
    text_h = bbox[3] - bbox[1]

    # Center it
    x = (drawing_width - text_w) // 2 - bbox[0]
    y = (drawing_height - text_h) // 2 - bbox[1]

    # Draw multiline text
    draw.multiline_text(
        (x, y),
        text,
        font=fitted_font,
        fill=0,
        spacing=spacing,
        align="center"
    )

    img = rotate_label(img, rotation)
    return pack_for_printer(img, preview)


def build_print_command(imagedata: bytes, density: int, copies: int) -> bytes:
    """
    Build the raw command stream for the printer using BITMAP.
    """
    header = (
        f"SIZE 14.0 mm,40.0 mm\r\n"
        f"GAP 5.0 mm,0 mm\r\n"
        f"DIRECTION 1,1\r\n"
        f"DENSITY {density}\r\n"
        f"CLS\r\n"
        f"BITMAP 0,0,{BYTES_PER_ROW},{ROTATED_HEIGHT_PX},0,"
    ).encode()

    footer = f"\r\nPRINT {copies}\r\n".encode()
    
    return header + imagedata + footer


def send_to_printer(device: str, payload: bytes) -> Optional[bytes]:
    """
    Open the serial device, send payload, and read a single response line.
    """
    try:
        with serial.Serial(device, 115200, timeout=3) as s:
            s.write(payload)
            return s.readline()
    except serial.SerialException as exc:
        print(f"Serial error: {exc}")
        return None


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Print image or text label to a P21-compatible printer."
    )

    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument(
        "-i",
        "--image",
        type=Path,
        help="Path to an image file to print.",
    )
    group.add_argument(
        "-t",
        "--text",
        type=str,
        help="Text to render as a centered label.",
    )

    parser.add_argument(
        "--font-size",
        type=int,
        default=DEFAULT_FONT_SIZE,
        help=f"Font size for text mode (default: {DEFAULT_FONT_SIZE}).",
    )
    parser.add_argument(
        "--font-name",
        type=str,
        default=DEFAULT_FONT,
        help=f"Path to a TTF font (default: {DEFAULT_FONT}).",
    )
    parser.add_argument(
        "--density",
        type=int,
        default=DEFAULT_DENSITY,
        help=f"Print density (default: {DEFAULT_DENSITY}).",
    )
    parser.add_argument(
        "--copies",
        type=int,
        default=DEFAULT_COPIES,
        help=f"Number of copies to print (default: {DEFAULT_COPIES}).",
    )
    parser.add_argument(
        "--device",
        type=str,
        default=DEFAULT_DEVICE,
        help=f"Serial device for printer (default: {DEFAULT_DEVICE}).",
    )
    parser.add_argument(
        "--rotation",
        type=int,
        choices=VALID_ROTATIONS,
        default=0,
        help="Rotate label content clockwise in degrees (default: 0).",
    )
    parser.add_argument(
        "--preview-only",
        action="store_true",
        help=(
            "Preview the label only and exit. "
            "Nothing is sent to the printer."
        ),
    )

    return parser.parse_args()


def main() -> None:
    args = parse_args()

    if args.preview_only:
        # Preview path: show only pre-rotated / human-readable images, no printing.
        if args.image:
            load_image(str(args.image), preview=True, rotation=args.rotation)
        else:
            render_text_label(
                text=args.text,
                font=args.font_name,
                font_size=args.font_size,
                preview=True,
                rotation=args.rotation,
            )
        return

    # Normal print path, no preview.
    if args.image:
        bitdata = load_image(
            str(args.image), preview=False, rotation=args.rotation
        )
    else:
        bitdata = render_text_label(
            text=args.text,
            font=args.font_name,
            font_size=args.font_size,
            preview=False,
            rotation=args.rotation,
        )

    command = build_print_command(bitdata, args.density, args.copies)
    response = send_to_printer(args.device, command)

    if response is not None and len(response) > 0:
        print(response)


if __name__ == "__main__":
    main()
