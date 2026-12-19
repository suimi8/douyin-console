import pytest
from console.accounts import Account, AccountStore, validate_proxy_url
from console.cryptobox import SecretBox


def test_account_proxy_sandbox_helpers(monkeypatch):
    monkeypatch.delenv("DY_ALLOW_PRIVATE_PROXY", raising=False)

    # Direct account
    acct_direct = Account(
        account_id="direct_001",
        label="Direct User",
        cookies={"sessionid": "abc"},
        sign_material={},
        proxy_url=None,
    )
    assert acct_direct.get_proxy_url() is None
    assert acct_direct.get_httpx_proxy() is None
    assert acct_direct.get_playwright_proxy() is None
    assert acct_direct.get_ffmpeg_proxy_args() == []
    assert acct_direct.get_websockets_proxy() is None
    assert acct_direct.get_urllib_opener() is not None

    # Proxied account (public IP)
    proxy_str = "http://user1:pass1@93.184.216.34:8080"
    acct_proxy = Account(
        account_id="proxy_002",
        label="Proxy User",
        cookies={"sessionid": "xyz"},
        sign_material={},
        proxy_url=proxy_str,
    )
    assert acct_proxy.get_proxy_url() == proxy_str
    assert acct_proxy.get_httpx_proxy() == proxy_str

    pw = acct_proxy.get_playwright_proxy()
    assert pw is not None
    assert pw["server"] == "http://93.184.216.34:8080"
    assert pw["username"] == "user1"
    assert pw["password"] == "pass1"

    ffmpeg_args = acct_proxy.get_ffmpeg_proxy_args()
    assert ffmpeg_args == ["-http_proxy", proxy_str]

    ws_proxy = acct_proxy.get_websockets_proxy()
    assert ws_proxy == proxy_str

    opener = acct_proxy.get_urllib_opener()
    assert opener is not None


def test_account_proxy_ssrf_guard(tmp_path, monkeypatch):
    monkeypatch.delenv("DY_ALLOW_PRIVATE_PROXY", raising=False)

    blocked_urls = [
        "http://127.0.0.1:8080",
        "http://169.254.169.254:80",
        "http://192.168.1.100:8080",
        "socks5://10.0.0.1:1080",
        "http://[::1]:7890",
        "http://localhost:7890",
        "file:///etc/passwd",
        "ftp://93.184.216.34:21",
    ]
    for bad in blocked_urls:
        with pytest.raises(ValueError):
            validate_proxy_url(bad)
        acct = Account(account_id="a1", label="A", proxy_url=bad)
        assert acct.get_proxy_url() is None

    st = AccountStore(str(tmp_path / "accounts.json"), box=SecretBox(str(tmp_path / "m.key")))
    with pytest.raises(ValueError):
        st.add("bad_proxy", {"sessionid": "s"}, proxy_url="http://127.0.0.1:7890")

    good = st.add("ok_proxy", {"sessionid": "s"}, proxy_url="http://93.184.216.34:8080")
    assert good.get_proxy_url() == "http://93.184.216.34:8080"

    with pytest.raises(ValueError):
        st.update(good.account_id, proxy_url="http://169.254.169.254/latest")
    # Failed update must not mutate existing proxy_url
    assert st.get(good.account_id).proxy_url == "http://93.184.216.34:8080"

    # Explicit opt-in allows private proxy, while invalid schemes remain blocked
    monkeypatch.setenv("DY_ALLOW_PRIVATE_PROXY", "1")
    priv = "http://user1:pass1@192.168.1.100:8080"
    assert validate_proxy_url(priv) == priv
    acct_priv = Account(account_id="p1", label="P", proxy_url=priv)
    assert acct_priv.get_proxy_url() == priv
    st.update(good.account_id, proxy_url=priv)
    assert st.get(good.account_id).get_proxy_url() == priv

    with pytest.raises(ValueError):
        validate_proxy_url("file:///etc/passwd")
