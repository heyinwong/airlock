"""Opens a synthetic (zero real PII) developer & AU screen-share rehearsal window for live demos."""

from __future__ import annotations

import AppKit
from Foundation import NSMakeRect


def _synthetic_valid_tfn() -> str:
    weights = (1, 4, 3, 7, 5, 8, 6, 9, 10)
    first8 = "87654321"
    d9 = sum(int(d) * w for d, w in zip(first8, weights[:8])) % 11
    return f"{first8[:3]} {first8[3:6]} {first8[6:8]}{d9}"


def _synthetic_valid_medicare() -> str:
    weights = (1, 3, 7, 9, 1, 3, 7, 9)
    first8 = "24567891"
    chk = sum(int(d) * w for d, w in zip(first8, weights)) % 10
    return f"{first8[:4]} {first8[4:8]}{chk} 1"


DEMO_CONTENT = f"""# Airlock — Live Screen-Share Rehearsal (100% Synthetic Values)

## 1. Developer .env & Cloud Credentials (Value-Only Precision)
OPENAI_API_KEY={"sk-" + "proj-AbCdEf1234567890XyZ987654"}
ANTHROPIC_API_KEY={"sk-" + "ant-api03-XyZ1234567890abcdefGHIJKL"}
DATABASE_URL=postgresql://admin:Sup3rS3cret!@db.internal:5432/prod
GITHUB_TOKEN={"ghp_" + "1234567890abcdefghijklmnopqrstuvwxyz"}
Authorization: Bearer {"eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9." + "eyJzdWIiOiIxMjM0NTY3ODkwIn0." + "dozjgNryP4J3jVmNHl0w5N_XgL0n3I9PlFUP0THsR8U"}

## 2. Safe Placeholders (Should Stay Unmasked!)
OPENAI_API_KEY=YOUR_API_KEY_HERE
DATABASE_PASSWORD=${{POSTGRES_PASSWORD}}
API_TOKEN=disabled

## 3. Australian Identity & Finance (Official Checksums)
Full Name: Alex Mercer
Contact: alice.mercer@example.com.au  |  Mobile: 0412 345 678
Tax File Number (ATO Mod-11): {_synthetic_valid_tfn()}
Medicare Card (Mod-10): {_synthetic_valid_medicare()}
Corporate Visa (Luhn valid): 4532 0151 1283 0366
Invalid Order ID (Luhn fails, stays readable): 4532 0151 1283 0367
BSB: 062-000  |  Account Number: 10293847
"""


def main() -> None:
    app = AppKit.NSApplication.sharedApplication()
    app.setActivationPolicy_(AppKit.NSApplicationActivationPolicyRegular)

    win = AppKit.NSWindow.alloc().initWithContentRect_styleMask_backing_defer_(
        NSMakeRect(160, 180, 920, 620),
        AppKit.NSWindowStyleMaskTitled
        | AppKit.NSWindowStyleMaskClosable
        | AppKit.NSWindowStyleMaskResizable,
        AppKit.NSBackingStoreBuffered,
        False,
    )
    win.setTitle_("Airlock — Synthetic Demo Fixture")

    scroll = AppKit.NSScrollView.alloc().initWithFrame_(NSMakeRect(0, 0, 920, 620))
    scroll.setHasVerticalScroller_(True)
    scroll.setAutoresizingMask_(AppKit.NSViewWidthSizable | AppKit.NSViewHeightSizable)

    tv = AppKit.NSTextView.alloc().initWithFrame_(NSMakeRect(0, 0, 920, 620))
    tv.setEditable_(True)
    tv.setBackgroundColor_(AppKit.NSColor.colorWithCalibratedRed_green_blue_alpha_(0.07, 0.09, 0.14, 1.0))
    tv.setTextColor_(AppKit.NSColor.colorWithCalibratedRed_green_blue_alpha_(0.90, 0.94, 0.98, 1.0))
    tv.setFont_(AppKit.NSFont.monospacedSystemFontOfSize_weight_(15.0, AppKit.NSFontWeightRegular))
    tv.setTextContainerInset_(AppKit.NSMakeSize(22, 20))
    tv.setString_(DEMO_CONTENT)

    scroll.setDocumentView_(tv)
    win.setContentView_(scroll)
    win.makeKeyAndOrderFront_(None)
    app.activateIgnoringOtherApps_(True)
    app.run()


if __name__ == "__main__":
    main()
