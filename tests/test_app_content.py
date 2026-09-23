"""playconsole.app_content: request bodies, enums, validation and the startupData
decoder — no browser, no network. Every expected body is the one captured from the
console's own Save button on 2026-09-17 and confirmed live on a test app."""
from __future__ import annotations

import asyncio
import base64
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from playconsole import app_content as ac
from playconsole.config import Config
from playconsole.create_app import PlayConsoleError

CFG = Config(developer_id="7882276190389985202")
APP = "4973645392773652346"
REF = {"1": {"1": "7882276190389985202"}, "2": {"1": APP}}


def _push(writes, results=None):
    """Run push_all with console_rpc replaced; return the calls it made. Used only
    where the test is about push_all itself — a body check just calls write_*."""
    calls = []

    async def fake_rpc(cfg, cs, **kw):
        calls.extend(cs)
        return results or [(200, "{}")] * len(cs)
    orig = ac.console_rpc
    ac.console_rpc = fake_rpc
    try:
        asyncio.run(ac.push_all(CFG, writes))
    finally:
        ac.console_rpc = orig
    return calls


def test_privacy_policy_request_matches_capture():
    _, c = ac.write_privacy_policy(CFG, APP, " https://x.com/p ")
    assert c["url"].endswith(f"/apps/{APP}/privacyPolicy")
    assert c["query"] == "&%24httpMethod=PATCH&updateMask.paths=url"
    assert c["body"] == {"1": "https://x.com/p"}


def test_ads_request_matches_capture():
    _, no = ac.write_ads_declaration(CFG, APP, False)
    _, yes = ac.write_ads_declaration(CFG, APP, True)
    assert no["body"] == {"1": 1} and yes["body"] == {"1": 2}
    assert no["query"] == "&%24httpMethod=PATCH&updateMask.paths=developer_declaration"
    assert no["url"].endswith("/adsDeclaration")


def test_category_and_contact_requests_match_capture():
    _, c = ac.write_category(CFG, APP, "lifestyle")
    assert c["url"].endswith("/storesettings")
    assert c["query"] == "&%24httpMethod=PATCH&updateMask.paths=app_category"
    assert c["body"] == {"1": REF, "3": {"1": 9}}
    _, k = ac.write_contact(CFG, APP, email="a@b.co", website="https://b.co")
    assert k["query"] == "&%24httpMethod=PATCH&updateMask.paths=app_contact_information"
    assert k["body"] == {"1": REF, "4": {"1": "a@b.co", "3": "https://b.co"}}


def test_target_audience_request_matches_capture():
    _, c = ac.write_target_audience(CFG, APP, ["18+", "16-17", "16_17"])
    assert c["url"].endswith("/targetAudienceContent")
    assert c["query"] == ("&%24httpMethod=PATCH&updateMask.paths=age_screen_present"
                          "&updateMask.paths=certified_ad_network&updateMask.paths=children_laws_compliance"
                          "&updateMask.paths=family_category&updateMask.paths=family_opt_in"
                          "&updateMask.paths=supported_audience&updateMask.paths=target_age_bands")
    assert c["body"] == {"1": [5, 6], "2": {}, "11": True, "12": 0}


def test_data_safety_request_matches_capture():
    _, c = ac.write_no_data_collection(CFG, APP)
    assert c["url"].endswith(f"/apps/{APP}/declarations/POLICY_DECLARATION_ID_PSL")
    assert c["query"] == "&%24httpMethod=PATCH"
    assert c["body"] == {"1": {"1": REF, "2": 3}, "2": [{"1": 5, "9": {"1": False}}], "5": False}


def test_access_financial_health_requests_match_capture():
    name, c = ac.write_app_access_unrestricted(CFG, APP)
    assert c["url"].endswith("/testingCredentials") and c["body"] == {"1": False, "3": True}
    assert c["query"] == ("&%24httpMethod=PATCH&updateMask.paths=android_testing_consent"
                          "&updateMask.paths=credentials&updateMask.paths=login_required")
    _, f = ac.write_no_financial_features(CFG, APP)
    assert f["url"].endswith("/declarations/POLICY_DECLARATION_ID_FINANCE") and f["query"] == "&%24httpMethod=PATCH"
    assert f["body"] == {"1": {"1": REF, "2": 20}, "2": [{"1": 87, "6": {"1": [130]}}], "5": False}
    _, h = ac.write_no_health_features(CFG, APP)
    assert h["url"].endswith("/declarations/POLICY_DECLARATION_ID_HEALTH")
    assert h["body"] == {"1": {"1": REF, "2": 26}, "2": [{"1": 185, "6": {"1": [330]}}], "5": False}
    _, g = ac.write_not_government(CFG, APP)
    assert g["url"].endswith("/declarations/POLICY_DECLARATION_ID_GOVERNMENT_APPS")
    assert g["body"] == {"1": {"1": REF, "2": 10}, "2": [{"1": 78, "9": {"1": False}}], "5": False}


def test_advertising_id_request_matches_capture():
    """Captured from the console's Save ('No') on 2026-09-23, read back as submitted."""
    name, c = ac.write_no_advertising_id(CFG, APP)
    assert c["url"].endswith(f"/apps/{APP}/declarations/POLICY_DECLARATION_ID_ADVERTISING_ID")
    assert c["query"] == "&%24httpMethod=PATCH"
    assert c["body"] == {"1": {"1": REF, "2": 6}, "2": [{"1": 66, "9": {"1": False}}], "5": False}


def test_needs_attention_names_the_required_items_still_unset():
    base = dict(ads=None, category=None, contact_email=None, contact_phone=None,
                contact_website=None, target_age_bands=[], data_safety_declared=True,
                content_rating=None)
    assert ac.AppContent(privacy_policy_url=None, **base).needs_attention() == [
        "privacy policy", "advertising ID declaration"]
    assert ac.AppContent(privacy_policy_url="https://x.com/p", advertising_id_declared=True,
                         **base).needs_attention() == []


def test_validation_refuses_while_building_the_request():
    """write_* validates as it builds, so a bad value raises before push_all is
    ever reached — there is nothing to send."""
    for build in (lambda: ac.write_privacy_policy(CFG, APP, "x.com/p"),
                  lambda: ac.write_category(CFG, APP, "GAMES"),
                  lambda: ac.write_contact(CFG, APP, email="nope"),
                  lambda: ac.write_contact(CFG, APP, email="a@b.co", website="b.co"),
                  lambda: ac.write_target_audience(CFG, APP, []),
                  lambda: ac.write_target_audience(CFG, APP, ["9_12"]),
                  lambda: ac.write_target_audience(CFG, APP, ["adults"])):
        try:
            built = build()
        except PlayConsoleError:
            continue
        raise AssertionError(f"should have been refused, but built {built}")


def test_push_all_sends_writes_in_order_and_reports_progress():
    """The shape production uses (__main__._push_content): build write_* tuples,
    hand the list to push_all. One tab, one call per write, original order."""
    writes = [ac.write_privacy_policy(CFG, APP, "https://x.com/p"),
              ac.write_ads_declaration(CFG, APP, False),
              ac.write_category(CFG, APP, "lifestyle")]
    done = []
    calls = []

    async def fake_rpc(cfg, cs, **kw):
        calls.extend(cs)
        return [(200, "{}")] * len(cs)
    orig = ac.console_rpc
    ac.console_rpc = fake_rpc
    try:
        asyncio.run(ac.push_all(CFG, writes, progress=done.append))
    finally:
        ac.console_rpc = orig
    assert [c["url"].rsplit("/", 1)[-1] for c in calls] == [
        "privacyPolicy", "adsDeclaration", "storesettings"]
    assert done == [name for name, _ in writes]


def test_push_all_stops_at_the_first_failure():
    """A later write must not be reported as pushed when an earlier one failed."""
    done = []
    writes = [ac.write_ads_declaration(CFG, APP, False),
              ac.write_category(CFG, APP, "lifestyle")]

    async def fake_rpc(cfg, cs, **kw):
        return [(403, '{"1":7,"2":"denied"}'), (200, "{}")]
    orig = ac.console_rpc
    ac.console_rpc = fake_rpc
    try:
        asyncio.run(ac.push_all(CFG, writes, progress=done.append))
    except PlayConsoleError as e:
        assert "HTTP 403" in str(e)
    else:
        raise AssertionError("a 403 on the first write must raise")
    finally:
        ac.console_rpc = orig
    assert done == [], "nothing may be reported as pushed once a write failed"


def test_non_200_is_an_error_with_the_body():
    try:
        _push([ac.write_ads_declaration(CFG, APP, True)], results=[(403, '{"1":7,"2":"no"}')])
    except PlayConsoleError as e:
        assert "HTTP 403" in str(e) and '"2":"no"' in str(e)
    else:
        raise AssertionError("a 403 must raise")


def test_enums_pin_verified_values():
    # GET storesettings on three real apps: ENTERTAINMENT=6, APP_WITH_NO_CATEGORY=57,
    # MAPS_AND_NAVIGATION=69; target-audience form: 13-15+16-17 -> [4,5], 18+ -> [6]
    assert ac.APP_CATEGORIES["ENTERTAINMENT"] == 6
    assert ac.APP_CATEGORIES["APP_WITH_NO_CATEGORY"] == 57
    assert ac.APP_CATEGORIES["MAPS_AND_NAVIGATION"] == 69
    assert ac.AGE_BANDS == {"5_AND_UNDER": 1, "6_8": 2, "9_12": 3, "13_15": 4, "16_17": 5, "18_PLUS": 6}


def test_decode_proto_reads_real_startup_payloads():
    privacy = "CkcKRWh0dHBzOi8vbWl0dGFsdmFnYWRpeWFwb2xpY3kuYmxvZ3Nwb3QuY29tLzIwMjYvMDYvcHJpdmFjeS1wb2xpY3kuaHRtbA=="
    assert ac.decode_proto(base64.b64decode(privacy)) == [
        (1, [(1, "https://mittalvagadiyapolicy.blogspot.com/2026/06/privacy-policy.html")])]
    assert ac.decode_proto(base64.b64decode("CAE=")) == [(1, 1)]
    ta = ac.decode_proto(base64.b64decode("CgcKAQYSAFgBEkVodHRwczovL21pdHRhbHZhZ2FkaXlhcG9saWN5LmJsb2dzcG90LmNvbS8yMDI2LzA2L3ByaXZhY3ktcG9saWN5Lmh0bWwaAFIAcAE="))
    assert ta[0] == (1, [(1, b"\x06"), (2, ""), (11, 1)])   # packed repeated enum: 18_PLUS


def test_content_rating_chain_matches_capture():
    """start -> read id/version -> PATCH answers + calculate -> apply + read back;
    bodies as captured from the console and confirmed live (state 4 = APPLIED)."""
    qref = {**REF, "3": {"1": "7"}}
    seen = []
    batches = iter([
        [(200, "{}"), (200, '{"1":' + __import__("json").dumps(qref) + ',"2":"10.0","4":{},"5":1}')],
        [(200, "{}"), (200, '{"1":{"2":{"1":[{"1":5,"3":1,"4":"Everyone"},{"1":6,"3":101,"4":"PEGI 3"}]}},"3":"2"}')],
        [(200, "{}"), (200, '{"1":' + __import__("json").dumps(qref) + ',"2":"10.0","5":4}')],
    ])

    async def fake_rpc(cfg, cs, **kw):
        seen.append(cs)
        return next(batches)
    orig = ac.console_rpc; ac.console_rpc = fake_rpc
    try:
        ratings = asyncio.run(ac.set_content_rating_no_content(CFG, APP, "a@b.co"))
    finally:
        ac.console_rpc = orig
    assert [r["4"] for r in ratings] == ["Everyone", "PEGI 3"]
    base = f"https://playconsoleapps-pa.clients6.google.com/v1/developers/7882276190389985202/apps/{APP}/contentRating"
    assert seen[0][0] == {"method": "POST", "url": base + ":startFilledQuestionnaire", "body": {"1": REF}, "query": ""}
    save = seen[1][0]
    assert save["url"] == base + "/7/filledIarcQuestionnaire"
    assert save["query"] == ("&%24httpMethod=PATCH&updateMask.paths=answers&updateMask.paths=email_address"
                             "&updateMask.paths=language_code")
    assert save["body"] == {"1": qref, "2": "10.0", "3": "a@b.co", "5": 1, "7": "en-GB",
                            "4": {"1": [{"1": q, "2": [r]} for q, r in ac.IARC_NO_CONTENT_ANSWERS]}}
    assert seen[1][1] == {"method": "POST", "url": base + "/7:calculate", "body": {"1": qref}, "query": ""}
    assert seen[2][0] == {"method": "POST", "url": base + "/7:applyRating", "body": {"1": qref, "2": "2"}, "query": ""}


def test_content_rating_refuses_other_questionnaire_version():
    async def fake_rpc(cfg, cs, **kw):
        return [(200, "{}"), (200, '{"1":{"3":{"1":"9"}},"2":"11.0","5":1}')]
    orig = ac.console_rpc; ac.console_rpc = fake_rpc
    try:
        asyncio.run(ac.set_content_rating_no_content(CFG, APP, "a@b.co"))
    except PlayConsoleError as e:
        assert "11.0" in str(e) and "nothing was submitted" in str(e)
    else:
        raise AssertionError("a different IARC version must be refused")
    finally:
        ac.console_rpc = orig


def test_delete_requires_matching_package_and_sends_deleteV2():
    seen = []

    async def fake_rpc(cfg, cs, **kw):
        seen.append(cs)
        if cs[0]["url"].endswith("/appSummaries/" + APP):
            return [(200, '{"1":{"1":{"1":"7882276190389985202"},"2":{"1":"' + APP + '"}},"2":"zz test","5":"com.zz.test"}')]
        return [(200, "{}")]
    orig = ac.console_rpc; ac.console_rpc = fake_rpc
    try:
        try:
            asyncio.run(ac.delete_draft_app(CFG, APP, "com.other.app"))
        except PlayConsoleError as e:
            assert "Nothing was deleted" in str(e)
        else:
            raise AssertionError("wrong package must refuse")
        assert len(seen) == 1                              # only the read happened
        assert asyncio.run(ac.delete_draft_app(CFG, APP, "com.zz.test")) == "zz test"
        assert seen[-1] == [{"method": "POST",
                             "url": f"https://playconsoleapps-pa.clients6.google.com/v1/developers/7882276190389985202/apps/{APP}/deleteV2",
                             "body": {"1": REF}, "query": "&%24httpMethod=DELETE"}]
    finally:
        ac.console_rpc = orig


def test_read_app_content_parses_the_responses():
    responses = [
        (200, '{"1":{"1":"t","2":"CkcKRWh0dHBzOi8vbWl0dGFsdmFnYWRpeWFwb2xpY3kuYmxvZ3Nwb3QuY29tLzIwMjYvMDYvcHJpdmFjeS1wb2xpY3kuaHRtbA=="}}'),
        (200, '{"1":{"1":"t","2":"CAE="}}'),
        (200, '{"1":{"1":"t","2":"CgcKAQYSAFgBEkVodHRwczovL21pdHRhbHZhZ2FkaXlhcG9saWN5LmJsb2dzcG90LmNvbS8yMDI2LzA2L3ByaXZhY3ktcG9saWN5Lmh0bWwaAFIAcAE="}}'),
        (200, '{"1":{"1":"t","2":"ChIIBRIMCKHUr9UGENiIqv8BSgA="}}'),
        (200, '{"1":{"1":{"1":"7882276190389985202"},"2":{"1":"' + APP + '"}},"3":{"1":9},"4":{"1":"a@b.co","3":"https://b.co"},"5":1}'),
        (200, '{"1":[{"1":{"1":"1"},"10":[{"1":4,"3":61,"4":"All ages"},{"1":5,"3":1,"4":"Everyone"},{"1":6,"3":101,"4":"PEGI 3"},{"1":2,"3":21,"4":"Rated for 3+"},{"1":1,"3":81,"4":"Rated for 3+","6":["RU"]}]}],"3":1}'),
        # Advertising ID (declaration 6), shaped as the live read-back after its Save:
        # {1: {1: question 66, 2: {submit time}, 9: answer}}.
        (200, '{"1":{"1":"t","2":"ChQIQhIMCJ3zzdUGEJjBnL4CSgA="}}'),
    ]
    async def fake_rpc(cfg, cs, **kw):
        assert [c["url"].rsplit("/", 1)[-1] for c in cs] == [
            "privacyPolicy:startupData", "adsDeclaration:startupData",
            "targetAudienceContent:startupData", "policyDeclarations:startupData", "storesettings",
            "filledQuestionnaireOverviews", "policyDeclarations:startupData"]
        assert cs[3]["body"]["13"]["2"] == 3 and cs[6]["body"]["13"]["2"] == 6
        return responses
    orig = ac.console_rpc; ac.console_rpc = fake_rpc
    try:
        st = asyncio.run(ac.read_app_content(CFG, APP))
    finally:
        ac.console_rpc = orig
    assert st.privacy_policy_url == "https://mittalvagadiyapolicy.blogspot.com/2026/06/privacy-policy.html"
    assert st.ads == "NO_ADS" and st.category == "LIFESTYLE"
    assert (st.contact_email, st.contact_phone, st.contact_website) == ("a@b.co", None, "https://b.co")
    assert st.target_age_bands == ["18_PLUS"] and st.data_safety_declared is True
    assert st.content_rating == "All ages / Everyone / PEGI 3 / Rated for 3+"
    assert st.advertising_id_declared is True


if __name__ == "__main__":
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn()
            print(f"ok  {name}")
    print("all checks passed")
