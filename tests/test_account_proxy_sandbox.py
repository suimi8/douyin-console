import pytest
from unittest.mock import MagicMock
from console.accounts import Account

def test_account_proxy_sandbox_helpers():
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

    # Proxied account
    proxy_str = "http://user1:pass1@192.168.1.100:8080"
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
    assert pw["server"] == "http://192.168.1.100:8080"
    assert pw["username"] == "user1"
    assert pw["password"] == "pass1"
    
    ffmpeg_args = acct_proxy.get_ffmpeg_proxy_args()
    assert ffmpeg_args == ["-http_proxy", proxy_str]
    
    ws_proxy = acct_proxy.get_websockets_proxy()
    assert ws_proxy == proxy_str

    opener = acct_proxy.get_urllib_opener()
    assert opener is not None
