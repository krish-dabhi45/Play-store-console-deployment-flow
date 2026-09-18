"""CLI: create a new Play Console app and print its numeric app id to stdout.

    python -m playconsole "My App" --package com.me.app [--language en-GB]
    python -m playconsole            # name/package from PLAY_APP_NAME/PLAY_APP_PACKAGE

App content (privacy policy, ads, category, contact, target audience, data
safety) can be pushed in the same run, or later to an existing app with --app-id:

    python -m playconsole "My App" --package com.me.app --privacy-policy https://… \
        --ads no --category LIFESTYLE --contact-email me@x.com --website https://x.com \
        --age-bands 18_PLUS --no-data-collection
    python -m playconsole --app-id 4973645392773652346 --ads yes

Checks the package with the console's availability call, then calls createAppV2 +
Play App Signing + Play Integrity inside your signed-in Chrome, then waits until
the app's dashboard data loads (GET apps/<id>/setup → 200). --form fills in the
real form instead. See GUIDE.md for the exact requests.

Exit codes: 0 ready (id on stdout) · 3 created but not fully ready (id on stdout)
· 1 not created, or "MAY have been created" (read the message) · 2 config /
Chrome / sign-in problem · 4 refused by the local cooldown guard (nothing sent).
"""
from __future__ import annotations

import argparse
import sys
import asyncio

from .cdp import CdpError
from .config import ConfigError, load_config
from . import app_content
from .create_app import (
    PlayConsoleError,
    QuotaCooldown,
    SessionExpired,
    SetupIncomplete,
    create_app_direct,
    create_app_form,
    dashboard_url,
)


def main() -> None:
    p = argparse.ArgumentParser(
        prog="playconsole", description="Create a Google Play Console app shell.")
    p.add_argument("app_name", nargs="?",
                   help="app display name (else PLAY_APP_NAME from .env)")
    p.add_argument("--package",
                   help="package name, e.g. com.me.app (else PLAY_APP_PACKAGE from .env; "
                        "required)")
    p.add_argument("--game", action="store_true", help="register as a game (overrides .env)")
    p.add_argument("--paid", action="store_true", help="paid app (overrides .env)")
    p.add_argument("--language", help="default language, e.g. en-US (overrides .env)")
    p.add_argument("--form", action="store_true",
                   help="fill in the real create form instead of calling the "
                        "endpoints directly (fallback; supports --game/--paid)")
    p.add_argument("--force", action="store_true",
                   help="skip the local quota cooldown guard (use only if you know "
                        "the per-account createAppV2 quota has reset)")
    p.add_argument("--env", default=".env", help="path to the .env file")
    c = p.add_argument_group("app content (pushed after create, or to --app-id)")
    c.add_argument("--app-id", help="existing app id: skip the create, only push content")
    c.add_argument("--privacy-policy", metavar="URL")
    c.add_argument("--ads", choices=["yes", "no"], help="does the app contain ads")
    c.add_argument("--category", metavar="NAME",
                   help="store category, e.g. LIFESTYLE, TOOLS, GAME_PUZZLE (see app_content.APP_CATEGORIES)")
    c.add_argument("--contact-email", metavar="EMAIL")
    c.add_argument("--contact-phone", metavar="PHONE", default="")
    c.add_argument("--website", metavar="URL", default="")
    c.add_argument("--age-bands", metavar="BAND", nargs="+",
                   help="target age bands: 13_15 16_17 18_PLUS (under-13 bands are not supported)")
    c.add_argument("--no-data-collection", action="store_true",
                   help="data safety: declare that the app collects/shares no required user data")
    c.add_argument("--no-sign-in-required", action="store_true",
                   help="sign-in details (app access): no part of the app is restricted")
    c.add_argument("--no-financial-features", action="store_true",
                   help="financial features declaration: the app provides none")
    c.add_argument("--no-health-features", action="store_true",
                   help="health declaration: the app has no health features")
    c.add_argument("--not-government", action="store_true",
                   help="government apps declaration: not developed by or for a government")
    c.add_argument("--content-rating", metavar="EMAIL",
                   help="complete the IARC questionnaire as 'All other app types' with every "
                        "content question answered No (rates Everyone / PEGI 3), using EMAIL "
                        "as the rating contact")
    c.add_argument("--show", action="store_true", help="print the app's current content after")
    d = p.add_argument_group("delete a never-published app")
    d.add_argument("--delete-app", metavar="APP_ID")
    d.add_argument("--confirm-package", metavar="PACKAGE",
                   help="required with --delete-app: must equal that app's package name")
    a = p.parse_args()

    try:
        cfg = load_config(a.env)
    except ConfigError as e:
        print(f"error: {e}", file=sys.stderr)
        sys.exit(2)
    if a.delete_app:
        if not a.delete_app.isdigit() or not a.confirm_package:
            print("error: --delete-app needs the numeric app id and --confirm-package <its package>",
                  file=sys.stderr)
            sys.exit(2)
        try:
            name = asyncio.run(app_content.delete_draft_app(cfg, a.delete_app, a.confirm_package))
        except (SessionExpired, CdpError) as e:
            print(f"error: {e}", file=sys.stderr); sys.exit(2)
        except PlayConsoleError as e:
            print(f"error: {e}", file=sys.stderr); sys.exit(1)
        print(f"deleted app {a.delete_app} ({name!r}, {a.confirm_package})", file=sys.stderr)
        return
    content = [x for x in (a.privacy_policy, a.ads, a.category, a.contact_email, a.age_bands,
                           a.content_rating) if x] or a.no_data_collection or a.show \
        or a.no_sign_in_required or a.no_financial_features or a.no_health_features \
        or a.not_government
    if a.contact_phone or a.website:
        if not a.contact_email:
            print("error: --contact-phone/--website need --contact-email too (they are one "
                  "record in the console)", file=sys.stderr)
            sys.exit(2)
    if a.app_id:
        if not a.app_id.isdigit():
            print(f"error: --app-id must be the numeric console app id, got {a.app_id!r}",
                  file=sys.stderr)
            sys.exit(2)
        if not content:
            print("error: --app-id needs at least one content option (or --show)", file=sys.stderr)
            sys.exit(2)
        try:
            _push_content(cfg, a, a.app_id)
        except SessionExpired as e:
            print(f"error: {e}", file=sys.stderr); sys.exit(2)
        except CdpError as e:
            print(f"error: {e}", file=sys.stderr); sys.exit(2)
        except PlayConsoleError as e:
            print(f"error: {e}", file=sys.stderr); sys.exit(1)
        print(a.app_id)
        return

    # CLI overrides .env; .env supplies the default so a bare run works.
    app_name = a.app_name or cfg.app_name
    if not app_name:
        print("error: no app name — pass it as an argument or set PLAY_APP_NAME in "
              ".env", file=sys.stderr)
        sys.exit(2)
    package = a.package or cfg.package_name
    is_game = a.game or cfg.is_game
    is_free = cfg.is_free and not a.paid
    # Content values are validated here, before the create, so a typo cannot leave a
    # created app with its content half-pushed.
    _validate_content(a)
    try:
        if a.form:
            import nodriver as uc
            app_id = uc.loop().run_until_complete(create_app_form(
                cfg, app_name=app_name, package=package, language=a.language,
                is_game=is_game, is_free=is_free, force=a.force))
        else:
            app_id = asyncio.run(create_app_direct(
                cfg, app_name=app_name, language=a.language, package=package,
                is_game=is_game, is_free=is_free, force=a.force))
    except QuotaCooldown as e:
        # Refused locally BEFORE contacting Google — no attempt was spent, no app
        # created. Exit 4 so callers can tell a self-imposed cooldown from a real
        # failure (1) or a session problem (2).
        print(f"error: {e}", file=sys.stderr)
        sys.exit(4)
    except CdpError as e:
        # Could not reach/attach to Chrome — raised before any request is sent.
        print(f"error: {e}", file=sys.stderr)
        sys.exit(2)
    except SessionExpired as e:
        # No login automation by design — the browser must already be signed in.
        print(f"error: {e}", file=sys.stderr)
        sys.exit(2)
    except SetupIncomplete as e:
        # The app WAS created; only a follow-up setup step didn't finish. Print the id
        # to stdout so it isn't lost, warn on stderr, exit 3 (distinct from a real
        # create failure) so callers can tell "created but incomplete" from "failed".
        print(f"warning: {e}", file=sys.stderr)
        print(f"dashboard: {dashboard_url(cfg, e.app_id)}", file=sys.stderr)
        print(e.app_id)
        sys.exit(3)
    except PlayConsoleError as e:
        print(f"error: {e}", file=sys.stderr)
        sys.exit(1)
    print(f"ready: {dashboard_url(cfg, app_id)}", file=sys.stderr)
    if content:
        try:
            _push_content(cfg, a, app_id)
        except PlayConsoleError as e:
            # The app exists; say exactly what did not get pushed, keep the id.
            print(f"warning: app {app_id} was created, but pushing its content stopped: {e}",
                  file=sys.stderr)
            print(app_id)
            sys.exit(3)
    print(app_id)


def _validate_content(a) -> None:
    if a.category:
        app_content.category_code(a.category)
    if a.age_bands:
        app_content.age_band_codes(a.age_bands)
    if a.privacy_policy:
        app_content.check_url("privacy policy URL", a.privacy_policy)
    if a.website:
        app_content.check_url("contact website", a.website)
    if a.contact_email is not None and "@" not in a.contact_email:
        raise PlayConsoleError(f"contact email is not an email address: {a.contact_email!r}")
    if a.content_rating is not None and "@" not in a.content_rating:
        raise PlayConsoleError(f"--content-rating needs an email address, got {a.content_rating!r}")


def _push_content(cfg, a, app_id: str) -> None:
    """Each write is one console call; the order is the console's App content
    page order. Progress goes to stderr as each one completes."""
    _validate_content(a)
    steps = []
    if a.privacy_policy:
        steps.append(app_content.write_privacy_policy(cfg, app_id, a.privacy_policy))
    if a.ads:
        steps.append(app_content.write_ads_declaration(cfg, app_id, a.ads == "yes"))
    if a.category:
        steps.append(app_content.write_category(cfg, app_id, a.category))
    if a.contact_email:
        steps.append(app_content.write_contact(
            cfg, app_id, email=a.contact_email, phone=a.contact_phone, website=a.website))
    if a.age_bands:
        steps.append(app_content.write_target_audience(cfg, app_id, a.age_bands))
    if a.no_data_collection:
        steps.append(app_content.write_no_data_collection(cfg, app_id))
    if a.no_sign_in_required:
        steps.append(app_content.write_app_access_unrestricted(cfg, app_id))
    if a.no_financial_features:
        steps.append(app_content.write_no_financial_features(cfg, app_id))
    if a.no_health_features:
        steps.append(app_content.write_no_health_features(cfg, app_id))
    if a.not_government:
        steps.append(app_content.write_not_government(cfg, app_id))
    progress = lambda n: print(f"pushed: {n}", file=sys.stderr)
    asyncio.run(app_content.push_all(cfg, steps, progress=progress))
    if a.content_rating:
        asyncio.run(app_content.set_content_rating_no_content(cfg, app_id, a.content_rating,
                                                              progress=progress))
        steps.append(("content rating", {}))
    if a.show or steps:
        state = asyncio.run(app_content.read_app_content(cfg, app_id))
        for k, v in state.__dict__.items():
            print(f"  {k}: {v}", file=sys.stderr)


if __name__ == "__main__":
    main()
