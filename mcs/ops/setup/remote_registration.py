"""Offer a personal enrollment on this Mac without printing a reusable secret or contacting a QR service."""

import os
import subprocess
import sys

# Give the private address to the system application via stdin. Never place it in argv, a file or a clipboard.
_OPEN = r"""ObjC.import('AppKit');
const input = $.NSFileHandle.fileHandleWithStandardInput.readDataToEndOfFile;
const link = $.NSString.alloc.initWithDataEncoding(input, $.NSUTF8StringEncoding);
if (!$.NSWorkspace.sharedWorkspace.openURL($.NSURL.URLWithString(link))) throw Error("open failed");"""
_QR = r"""ObjC.import("AppKit");
ObjC.import("Quartz");
const data = $.NSFileHandle.fileHandleWithStandardInput.readDataToEndOfFile;
const qr = $.CIFilter.filterWithName("CIQRCodeGenerator");
qr.setValueForKey(data, "inputMessage");
qr.setValueForKey($("M"), "inputCorrectionLevel");
const bitmap = qr.outputImage;
const side = Math.round(bitmap.extent.size.width);
if (!(side > 20 && side <= 177)) throw Error("QR");
const scale = Math.max(3, Math.floor(390 / (side + 8)));
const size = (side + 8) * scale;
const code = $.NSImage.alloc.initWithSize($.NSMakeSize(size, size));
code.lockFocus;
$.NSColor.whiteColor.setFill;
$.NSRectFill($.NSMakeRect(0, 0, size, size));
$.NSGraphicsContext.currentContext.imageInterpolation = $.NSImageInterpolationNone;
const rep = $.NSCIImageRep.imageRepWithCIImage(bitmap);
rep.drawInRect($.NSMakeRect(scale * 4, scale * 4, scale * side, scale * side));
code.unlockFocus;
const preview = $.NSImageView.alloc.initWithFrame($.NSMakeRect(0, 0, size, size));
preview.image = code;
preview.imageScaling = $.NSImageScaleNone;
const box = $.NSAlert.alloc.init;
box.messageText = "ケアボードにiPhoneを登録";
box.informativeText = "このMacと同じアカウントでTailscaleに接続し、カメラで読み取ってください。\n登録済みの職員は氏名を空欄にして「登録して開く」を押します。\n30分以内に1回だけ使えます。登録したら閉じてください。";
box.accessoryView = preview;
box.addButtonWithTitle("閉じる");
box.window.sharingType = $.NSWindowSharingNone;
box.window.level = $.NSFloatingWindowLevel;
$.NSApplication.sharedApplication.activateIgnoringOtherApps(true);
box.runModal;"""


def available():
    """These presentation options use only the built-in macOS frameworks."""
    return sys.platform == "darwin" and os.access("/usr/bin/osascript", os.X_OK)


def present(address, *, qr):
    """Do not treat opening the page or dismissing the QR code as successful registration."""
    try:
        subprocess.run(["/usr/bin/osascript", "-l", "JavaScript", "-e", _QR if qr else _OPEN],
                       input=address, text=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                       timeout=1800 if qr else 30, check=True)
    except (OSError, subprocess.SubprocessError):
        return False
    return True
