import base64, struct, time, collections, json, os

SAMPLES = [
    "x70fDwXJdZ5cad/SYKYRCf2UfzgMNT8y8FTdROOTyPPDyHtTTWP40NtpcxzOXgKl98Bziq17ddT/bfVcN4UzpFnkqmkkS04WyU25V70ogqqXTtidLNyzSLRFKw0FUYsFlQC4NAk56sBjIdo5nrCwAQ-CF/4rBcYD/Z3GVIYCE29sUCujkn/Ia5jhPwtqMf==",
    "EJsRktyLEdmnPVMtuKYWCv/lP06MNPSyZFTdb9QTyPTyLHeT0SPX0NSpnxFOXo/UVWpiiKV7kdTlYdxcZsUspKnkFmkfSNJRf0/CVtsLhqqhGUidLqSsSLUFFwMCUYsFlACXNlgR6sBE2E95VH9sAQ-Cz/-nB5YDQ13vVlzCN29mUAWjk9/9a-jpNhwqtE==",
    "Ev0RDzWwx2QcadMSYOERCRQUiUoMNTWyNeidbeMTSPPLL7eTTbN40OGkJxFcXLKUnRphio37DdP/bxdcq0UipqHkqmkvSp06fU2nVt0o0qqgGtidDNSzSwRzuwMeUYsF-ACXNAD51sBj2Do59H9TAdlCq/4NBbRDOZ3UVAYCT2ysUWSjkn/Ia5JDYX7qlj==",
    "E74fge6LmxWcaV/GucYyCRplgMDlrTSybaTKRoQT9OKBLH0YsRPX0nGpnxzOhgClVRBTiKl7ddFlYVncZsUspK9kwmpvSYiSjU/cVt0ogqqgTUkdEqyzSwWFqw0C0QGFe5CXNAgRlssE2x95Iq9iAd-Sw/-r-5bDOp-vVlTCN29s0C8jix/5aVSdOwGq4E==",
    "EXUfDttLmx/RcdMG8CYyCfpU2UEANPuyAFT/WenTyxTuyHUYsRNJ0rbprxFaXg/lImB0io-7DdzMbnncZsU0pF9pumkvSQ06js25Vyso2qwgGlidLNSkSzWFFwMKUO4F-59XNlkRAssE2xo5IqChABlSK/4nBbYDKp-7VAzCi29RUCSjwo2AaVb2TXkqZf==",
    "EyUnkeUyQp8VPV/buCbhe7olT09MNTWyBBi/WPnT7PF0yHMTaWNt0xGXjoKV4NWm98piio1HpDeMbDdcZsUhpo9kLmpfuNkf60/VVS0o2qqXGUvdDHy0SuRFFwMFUYGFa/C7N1DRUssJIE25IrCTAQ5CK/4NB5YD/3-tV1YCi29R0S8jwn/na3jDEwwqAj==",
    "Oj4jkt67QxmVPVMSYOYjCRQU-My/rPWyCaioWtxTexOLy1FYTuNU0PGkjxzOhoAUVRBTiKV7pdPAbdncqsXzpFHpKmpvSzvjy42VVtmo/qwhGlkdDrSwSLWFFw0FUm4Fa/9GNAhRWssjId25Iq9hAd5CL/-rBbbDK1-JVAuSP2ym0SSjin2IaVJpThtq5j==",
    "Qj05keWEdq5nFdKSmOE6C4Ql/FfMNPWyxMTxSJPT9OOTLHzTsbPX0j6krPPOhL/UnmB0iF3HkdTSbjjaqs1LDonpFmkDSm4by42CV7mLhqwhGUidgrSkSuUFowMK0YTFeACUN1kR1sBi2E95nqCkAQlSF/4xB5YDKZ-UVIzCi29s0CWjho/ca3bdNhTqcD==",
    "Y70nkz6wOd8VOV/bmcE6CRMUhld/rBWyNeTObC1THNFpy7zTsbP40cSpaxzahgAU98pkiF3HpdPAbnxcNsXspF9kFmpfSO0SyU2AVt8oZqwhTlidgNyiSuUFFwMe0mGFl/CJN1kRAsBE2E259qC0Ap5Cz/4x-cYDK337VIuSN29RUASjhx2caVtDxXGqwf==",
    "YfsVkwyJdqmVKVFbmcEjCvBUfloMNBSyZeiKbeMTSPPLyXMT0SNU0OGkjxFPX2AU98Bhio3HkdPlbxdcZUUTpqrpqmpDSFUyyU25VS8L2qwhGlJdEHykSzRzow0K0OTFl59JNIh5UssiIx259NC0Ad-SF/4xB5RD/Z-vVIzSY2ys0SWjk9/Va3jpT7tqEE==",
    "dJs5Dty7YNWfFdMGmcbsebdUmzE/rPWyUBTobxoKeNF8L1Mb0RN40aGpjxu3sgW8IWBwiqVHmDtlbEdcNdXh329kKmpkusT6jA9cVU8LZHLWGBJhrquhKEbNHJaa/RRLa/1tx480sGGLIDnWipctU7f=",
    "dj45k7UyEoQROd/bmKb0eblUG0IlNPuyAMToS71utNFNL7FbuYPv0Nbpaxu34g88ImpiiK1HsDelbDncpIXi3ZnpFmkDSZiRfQCcVUfLhHE0Gskh3quzKEbNyJaP/bRL-51Gxf80QGGyIdcRD2BUWD==",
    "m64RgFUiY25bad/G8CYRC4-lfzL/rPuyGFidbanP9NzFLHeGuYNJ0ObpjxFcXLClVmBwiqlHDdF/YEdbZsXTpqHkKmkvuFT6y02cVUmohqwgTlkdDqSiSuRFFw0Fl/TTuCptx963UUpjXxeAiHC8W2F9SCex-SY0FHPAp1y9cDbUpByTVx/VCa6A-1j=",
    "xJUjDwtEQqAjcdFGmOESC4ZUoenArP8yGeTOROxPeOPtL7UGsmPG0nDpnOzahoKlnWBhiK17BdTtbjxPp0XOBqnkwmkfSkhSyU2nVyXLZqiXTeJdDNywSuWFLw0CUOTF-5CXN1h5XssJIE25Iq9iAp5Cw/-N-RbDOp-4VITSP2y4UAujwo2Ca-fkFh-a",
    "xJUnkHWLYoRfFVKGuKYyCv/UpUn/rsSyMFTxbw-TyNPcL7tTTuNG0atkaxzchgKUn8BkioVHddT/Yfdcp0U0pKnpLmpDSBUfj0/VV7mL/qwXGlkdgqShSuRFuw0CUYTFeQ94NIk5IssEId25VHCiAdlSo/4NB5RDOZ3UV1TCY29s0WSjhn/Va-tDxXsq3D==",
    "DfsjDFXydp/nadFS8cYbCRllwuolNsSyUPT2RNxPHOPzy1UGuYN7so4kaOPPXgKl9RBhiKl7QdzebxDbN41ypKnpLmpfudG6fU2cV6so/qq6TlidLNyTSwUFKwMFl/sTuOpvx9X3IUkjhdeAiH9gWZK9yCenBWb0PrNIplJ9cDcWpsLTIn/9enyAYqj=",
    "E645h7XJOqWVedMt8cYjC4MUuMIMrTSyQaTQWyqPHOY1LXlTTuNU0PtpjxzOho/UI8phiFIHkdP/YExcqUXTpKnkomkDuEib64/nVSfLhqNhGlvdgHSsSL4zKwMKUmsFa59vN1g56ssEIdo59NCTAp-CF/4NBcRDQp3JV1uSx2ym0S8jwn/Ia-v2qhIA",
    "EyUjDqWLQoRcKVKS8KE6CR/UzeIMrB8yOFTQRnqTHNusL7eYsuN40OSpGxFahLCU9mB0iFVHpdPlbEdcpsUhpK9kLmkkSdXyj42AVtvLMqiXGtJdLqykSzRFuwMCUmGFe/9vNIh51ssJ2D95Vr9zAB-Cu/-NBRRD/33vV1zSN2ym0ASjkn2ca56kLhIS",
]

ALPHA = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/"

dec = []
for s in SAMPLES:
    if len(s) % 4 != 0:
        # base64 长度必须是 4 的倍数；截断到最近的有效长度
        keep = (len(s) // 4) * 4
        print("[warn] sample len=%d invalid, truncated to %d: ...%s" % (len(s), keep, s[-14:]))
        s = s[:keep]
    try:
        b = base64.b64decode(s, validate=False)
    except Exception as e:
        print("[skip] %s : %s" % (s[:16], e))
        continue
    dec.append((s, b))

print("=" * 78)
print("### a_bogus base64 解码后的字节结构")
print("=" * 78)
for s, b in dec:
    print("len(b64)=%-4d len(bytes)=%-4d  head=%s  tail=%s" % (
        len(s), len(b), b[:16].hex(), b[-12:].hex()))

print("\n### 各位置字节熵 / 变化性")
n = max(len(b) for _, b in dec)
same = []
for i in range(min(n, 160)):
    vals = set(b[i] for _, b in dec if len(b) > i)
    if len(vals) == 1:
        same.append(i)
print("所有样本相同的位置(前160B): %s" % same)

print("\n### 前 24 字节逐样本")
for s, b in dec:
    print("  %s" % b[:24].hex())

# 尝试解析为可能的字段
print("\n### 字段猜测：32-bit 大端时间戳扫描")
now = int(time.time())
best = []
for s, b in dec:
    for off in range(0, min(len(b) - 4, 40)):
        v = struct.unpack(">I", b[off:off + 4])[0]
        if abs(v - now) < 86400 * 3:
            best.append((s[:12], off, v, v - now))
        v2 = struct.unpack("<I", b[off:off + 4])[0]
        if abs(v2 - now) < 86400 * 3:
            best.append((s[:12], off, v2, v2 - now))
for t, off, v, d in best[:30]:
    print("  sample=%s off=%-3d val=%-12d delta=%+ds" % (t, off, v, d))
if not best:
    print("  (未找到 32-bit 时间戳；可能是 ms 或加密)")

# ms 时间戳
print("\n### 64-bit 毫秒时间戳扫描")
nowms = int(time.time() * 1000)
found64 = []
for s, b in dec:
    for off in range(0, min(len(b) - 8, 40)):
        v = struct.unpack(">Q", b[off:off + 8])[0]
        if abs(v - nowms) < 86400 * 3000:
            found64.append((s[:12], off, v, (v - nowms) / 1000))
for t, off, v, d in found64[:20]:
    print("  sample=%s off=%-3d val=%-16d delta=%+.0fs" % (t, off, v, d))
if not found64:
    print("  (无)")