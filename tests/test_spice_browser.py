"""Opt-in browser smoke test against a minimal simulated SPICE guest.

RUN_BROWSER_TESTS=1 python -m pytest tests/test_spice_browser.py -q
Requires playwright and its Chromium browser (or PLAYWRIGHT_CHROMIUM_PATH).
This validates the real vendored protocol client, not real-VM performance.
"""

import base64
import json
import os
import queue
import socketserver
import struct
import threading
import time

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from flask import has_request_context, request
import pytest
from werkzeug.serving import make_server

import main
from spice_bridge import SpiceBridge
from test_spice import certificates, response  # shared certificate fixture

pytestmark = pytest.mark.skipif(os.environ.get("RUN_BROWSER_TESTS") != "1", reason="opt-in browser test")


def read_exact(stream, size):
    data = b""
    while len(data) < size:
        chunk = stream.recv(size - len(data))
        if not chunk:
            raise EOFError
        data += chunk
    return data


def message(kind, body):
    return struct.pack("<HI", kind, len(body)) + body


@pytest.mark.parametrize("agent_enabled,mouse_mode,clipboard_selection", [(False, 2, True), (True, 2, True), (False, 1, True), (True, 2, False)])
def test_browser_renders_guest_accepts_input_and_reconnects(certificates, monkeypatch, tmp_path, agent_enabled, mouse_mode, clipboard_selection):
    from playwright.sync_api import sync_playwright, expect

    key = rsa.generate_private_key(public_exponent=65537, key_size=1024)
    public = key.public_key().public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)
    keyboard_received = threading.Event()
    pointer_received = threading.Event()
    authenticated_channels = []
    failures = []
    received_clipboards = queue.Queue()
    clipboard_request_ready = threading.Event()
    clipboard_request_ready.set()
    repeat_clipboard_request = threading.Event()
    received_inputs = queue.Queue()
    received_resizes = queue.Queue()
    received_files = queue.Queue()
    upload_file = bytes(range(256)) * 769
    guest_file = b"guest\x00binary\xfffile"
    file_reads = []
    guest_text = "VM café — こんにちは 😀\n" * 800
    guest_clipboard = guest_text
    host_text = "Host café — こんにちは 😀\n" * 800
    # Windows agents may advertise by-demand clipboard without X11 selections.
    clipboard_caps = 32 | (64 if clipboard_selection else 0)
    clipboard_formats = struct.pack("<II", 0, 1) if clipboard_selection else struct.pack("<I", 1)

    def agent_message(kind, payload):
        return struct.pack("<IIQI", 1, kind, 0, len(payload)) + payload

    def send_agent(stream, data):
        # Split even the header, and use >2 KiB text to exercise reassembly.
        chunks = [data[:7], data[7:19]] + [data[i:i + 2048] for i in range(19, len(data), 2048)]
        for chunk in chunks:
            stream.sendall(message(109, chunk))

    class Guest(socketserver.BaseRequestHandler):
        def handle(self):
            try:
                self.request.settimeout(10)
                header = b""
                while not header.endswith(b"\r\n\r\n"):
                    header += read_exact(self.request, 1)
                assert header.startswith(b"CONNECT pvespiceproxy:")
                headers = dict(line.split(b":", 1) for line in header.split(b"\r\n")[1:] if line)
                expected_host = (certificates.config["host"] + ":" + str(certificates.config["tls-port"])).encode()
                if headers.get(b"Host", b"").strip() != expected_host:
                    self.request.sendall(b"HTTP/1.0 401 invalid ticket\r\n\r\n")
                    return
                self.request.sendall(b"HTTP/1.0 200 OK\r\n\r\n")
                with certificates.context.wrap_socket(self.request, server_side=True) as stream:
                    link = read_exact(stream, 16)
                    assert link[:4] == b"REDQ"
                    body = read_exact(stream, struct.unpack_from("<I", link, 12)[0])
                    channel = body[4]
                    reply = struct.pack("<I", 0) + public + struct.pack("<IIII", 1, 0, 178, 11)
                    stream.sendall(b"REDQ" + struct.pack("<III", 2, 2, len(reply)) + reply)
                    authentication = read_exact(stream, 132)
                    password = key.decrypt(authentication[4:], padding.OAEP(
                        mgf=padding.MGF1(hashes.SHA1()), algorithm=hashes.SHA1(), label=None))
                    assert password == certificates.config["password"].encode() + b"\0"
                    authenticated_channels.append(channel)
                    stream.sendall(struct.pack("<I", 0))
                    # Keep authenticated channels open while browser assertions
                    # or clipboard transfers run on a different channel.
                    stream.settimeout(None)
                    if channel == 1:  # main init + display/input channel list
                        stream.sendall(message(103, struct.pack("<8I", 42, 1, mouse_mode, mouse_mode, int(agent_enabled), 32, 0, 0)))
                        stream.sendall(message(104, struct.pack("<I4B", 2, 2, 0, 3, 0)))
                        if agent_enabled:
                            # Capabilities + clipboard ownership can share one data stream.
                            send_agent(stream, agent_message(6, struct.pack("<II", 0, clipboard_caps))
                                       + agent_message(7, clipboard_formats))
                    elif channel == 2:  # primary display surface and solid fill
                        stream.sendall(message(314, struct.pack("<5I", 0, 640, 480, 32, 1)))
                        fill = (struct.pack("<5IB", 0, 0, 0, 480, 640, 0)
                                + struct.pack("<BIH", 1, 0x285078, 8) + bytes(13))
                        stream.sendall(message(302, fill))
                    elif channel == 3:
                        stream.sendall(message(101, struct.pack("<H", 0)))
                    agent_buffer = bytearray()
                    outgoing_files = {}
                    motions = 0
                    while True:
                        kind, size = struct.unpack("<HI", read_exact(stream, 6))
                        payload = read_exact(stream, size)
                        if channel == 3 and kind in (101, 102, 103, 111, 112, 113, 114):
                            # Validate wire bodies, not just the presence of a
                            # message. Relative motion has no display-id byte.
                            assert size == {101: 4, 102: 4, 103: 2, 111: 10, 112: 11, 113: 3, 114: 3}[kind]
                            received_inputs.put((kind, payload))
                            if kind in (111, 112):
                                motions += 1
                                if motions % 4 == 0:
                                    stream.sendall(message(111, b""))
                        if channel == 1 and kind == 107:
                            # Client->guest agent messages are fragmented as well.
                            agent_buffer.extend(payload)
                            stream.sendall(message(110, struct.pack("<I", 1)))
                            while len(agent_buffer) >= 20:
                                _, agent_kind, _, length = struct.unpack_from("<IIQI", agent_buffer)
                                if len(agent_buffer) < 20 + length:
                                    break
                                agent_body = bytes(agent_buffer[20:20 + length])
                                del agent_buffer[:20 + length]
                                if agent_kind == 2:  # monitor config; simulate a guest ignoring resize
                                    count, flags, height, width, depth, x, y = struct.unpack("<7I", agent_body)
                                    assert (count, flags, depth, x, y) == (1, 0, 32, 0, 0)
                                    received_resizes.put((width, height))
                                elif agent_kind == 8:  # client requests guest clipboard
                                    assert agent_body == clipboard_formats
                                    clipboard_bytes = guest_clipboard.encode()
                                    send_agent(stream, agent_message(4, clipboard_formats + clipboard_bytes))
                                    if len(clipboard_bytes) > 2 * 1024 * 1024:
                                        # A later guest copy should still reach the live console.
                                        send_agent(stream, agent_message(7, clipboard_formats))
                                elif agent_kind == 7:  # client offers text
                                    assert agent_body == clipboard_formats
                                    assert clipboard_request_ready.wait(10)
                                    send_agent(stream, agent_message(8, clipboard_formats))
                                elif agent_kind == 4:
                                    assert agent_body[:len(clipboard_formats)] == clipboard_formats
                                    received_clipboards.put(agent_body[len(clipboard_formats):].decode())
                                    if repeat_clipboard_request.is_set():
                                        repeat_clipboard_request.clear()
                                        send_agent(stream, agent_message(8, clipboard_formats))
                                    else:
                                        # A later guest copy replaces ownership, as in a real desktop.
                                        send_agent(stream, agent_message(7, clipboard_formats))
                                elif agent_kind == 10:  # file transfer start
                                    task_id = struct.unpack_from("<I", agent_body)[0]
                                    metadata = agent_body[4:].rstrip(b"\x00").decode("utf-8")
                                    assert "name=caf\u00e9.txt" in metadata
                                    outgoing_files[task_id] = bytearray()
                                    send_agent(stream, agent_message(11, struct.pack("<II", task_id, 0)))
                                elif agent_kind == 12:  # file transfer data
                                    task_id, length = struct.unpack_from("<IQ", agent_body)
                                    outgoing_files[task_id].extend(agent_body[12:])
                                    assert len(agent_body) - 12 == length
                                    assert len(outgoing_files[task_id]) <= len(upload_file)
                                    if len(outgoing_files[task_id]) == len(upload_file):
                                        received_files.put(bytes(outgoing_files.pop(task_id)))
                                        send_agent(stream, agent_message(11, struct.pack("<II", task_id, 3)))
                        if channel == 3 and kind == 101:
                            keyboard_received.set()
                        if channel == 3 and kind == 113:
                            pointer_received.set()
            except (EOFError, OSError):
                pass
            except Exception as exc:
                failures.append(exc)

    class Proxy(socketserver.ThreadingTCPServer):
        daemon_threads = True

    bridge = SpiceBridge(main.spice_cookie_owner)
    monkeypatch.setattr(main, "spice_bridge", bridge)
    monkeypatch.setitem(main.app.config, "CHECKOUT_DATA_DIR", str(tmp_path / "checkout"))
    vm_state = {"status": "running", "task_polls": 0, "deny_power": False, "stale_session_reads": 0}
    power_actions = []
    clipboard_settings = {}

    def proxmox_get(path, **kwargs):
        if path == "/cluster/resources":
            status = vm_state["status"]
            if vm_state["stale_session_reads"] and has_request_context() and request.endpoint == "spice_session":
                vm_state["stale_session_reads"] -= 1
                status = "stopped"
            return response([{"vmid": 101, "type": "qemu", "node": "node-b", "status": status}])
        if path.startswith("/nodes/node-b/tasks/"):
            vm_state["task_polls"] += 1
            if vm_state["task_polls"] == 1:
                return response({"status": "running"})
            if vm_state["status"] == "stopped":
                vm_state["stale_session_reads"] = 1
            vm_state["status"] = "running"
            return response({"status": "stopped", "exitstatus": "OK"})
        if path == "/nodes/node-b/qemu/101/agent/file-read":
            assert kwargs["params"]["file"] == "/home/user/guest.bin"
            offset = kwargs["params"]["offset"]
            file_reads.append(offset)
            end = min(offset + 5, len(guest_file))
            return response({"content": base64.b64encode(guest_file[offset:end]).decode(),
                             "bytes-read": end - offset, "truncated": end < len(guest_file)})
        assert path == "/nodes/node-b/qemu/101/config"
        assert kwargs["params"] == {"current": 1}
        return response({"vga": "qxl,memory=128", "description": json.dumps({
            "AccessForge": {"file_upload": True, "file_download": True, **clipboard_settings}})})

    def proxmox_post(path, **kwargs):
        if path.endswith("/spiceproxy"):
            return response(certificates.config)
        if vm_state["deny_power"]:
            return response(None, 403)
        assert path in ("/nodes/node-b/qemu/101/status/start", "/nodes/node-b/qemu/101/status/reboot")
        power_actions.append(path.rsplit("/", 1)[-1])
        vm_state["task_polls"] = 0
        return response("UPID:node-b:power-task:")

    monkeypatch.setattr(main, "proxmox_get", proxmox_get)
    monkeypatch.setattr(main.requests, "get", lambda url, **kwargs: proxmox_get(url.split("/api2/json", 1)[1], **kwargs))
    monkeypatch.setenv("ENABLE_VM_FILE_UPLOAD", "true")
    monkeypatch.setenv("ENABLE_VM_FILE_DOWNLOAD", "true")
    monkeypatch.setattr(main, "proxmox_post", proxmox_post)
    monkeypatch.setenv("SPICE_PROXY_HOST", "127.0.0.1")
    original_session = main.app.view_functions["spice_session"]

    # In this test there is no Nginx; route the same authenticated browser to
    # the bridge's random local port. Production always uses same-origin WSS.
    def local_session(**kwargs):
        result = original_session(**kwargs)
        if getattr(result, "status_code", None) == 200:
            payload = result.get_json()
            port = bridge.server.sockets[0].getsockname()[1]
            payload["websocket"] = f"http://127.0.0.1:{port}" + payload["websocket"]
            result.set_data(main.app.json.dumps(payload))
        return result

    monkeypatch.setitem(main.app.view_functions, "spice_session", local_session)
    with Proxy(("127.0.0.1", 0), Guest) as proxy:
        monkeypatch.setenv("SPICE_PROXY_PORT", str(proxy.server_address[1]))
        threading.Thread(target=proxy.serve_forever, daemon=True).start()
        bridge.start(port=0)
        http = make_server("127.0.0.1", 0, main.app, threaded=True)
        threading.Thread(target=http.serve_forever, daemon=True).start()
        origin = f"http://127.0.0.1:{http.server_port}"
        cookie = main.app.session_interface.get_signing_serializer(main.app).dumps({
            "pve_ticket": "browser-test-ticket", "pve_csrf": "test-csrf", "pve_login_time": time.time(),
        })
        try:
            with sync_playwright() as playwright:
                browser_type = os.environ.get("PLAYWRIGHT_BROWSER", "chromium")
                browser = getattr(playwright, browser_type).launch(**(
                    {"executable_path": os.environ["PLAYWRIGHT_CHROMIUM_PATH"]}
                    if browser_type == "chromium" and os.environ.get("PLAYWRIGHT_CHROMIUM_PATH") else {}))
                page = browser.new_page(viewport={"width": 1100, "height": 760})
                # Exercise permission outcomes without reading or changing the
                # developer's real system clipboard. Wire transfers remain real.
                page.add_init_script("""(() => {
                  window.clipboardTest = {text: '', reads: 0, writes: [], denied: false};
                  Object.defineProperty(navigator, 'clipboard', {configurable: true, value: {
                    readText: async () => {
                      clipboardTest.reads++;
                      if (clipboardTest.pending) return new Promise(resolve => clipboardTest.resolve = resolve);
                      if (clipboardTest.denied) throw new DOMException('Denied', 'NotAllowedError');
                      return clipboardTest.text;
                    },
                    writeText: async text => {
                      if (clipboardTest.denied) throw new DOMException('Denied', 'NotAllowedError');
                      clipboardTest.writes.push(text);
                      clipboardTest.text = text;
                    }
                  }});
                })();""")
                errors = []
                page.on("pageerror", lambda error: errors.append(str(error)))
                browser.contexts[0].add_cookies([{"name": "session", "value": cookie, "url": origin}])
                page.goto(origin + "/open?node=node-a&vmid=101&vtype=qemu")
                expect(page.locator("canvas")).to_be_visible(timeout=15000)
                expect(page.locator("#status")).to_contain_text("Connected")
                expect(page.get_by_role("link", name="AccessForge", exact=True)).to_have_count(0)
                expect(page.locator("#console-controls")).to_be_hidden()
                expect(page.get_by_role("button", name="Disconnect", exact=True)).to_have_count(0)
                expect(page.locator("#controls-alert")).to_be_hidden()
                expect(page.get_by_role("button", name="Open console controls")).to_be_visible()
                display_bounds = page.locator("#spice-area").bounding_box()
                page.get_by_role("button", name="Open console controls").click()
                expect(page.locator("#file-panel")).to_be_visible()
                expect(page.locator("#file-panel > summary")).to_have_text("File Transfer")
                expect(page.locator("#file-upload")).to_be_hidden()
                page.locator("#file-panel > summary").click()
                expect(page.locator("#file-upload")).to_be_visible()
                if agent_enabled:
                    expect(page.locator("#file-upload")).to_be_enabled()
                    page.locator("#file-upload").set_input_files({
                        "name": "caf\u00e9.txt", "mimeType": "application/octet-stream", "buffer": upload_file,
                    })
                    assert received_files.get(timeout=5) == upload_file
                    expect(page.locator("#file-upload-status")).to_contain_text("Sent caf\u00e9.txt")
                else:
                    expect(page.locator("#file-upload")).to_be_disabled()
                page.locator("#file-download-path").fill("/home/user/guest.bin")
                with page.expect_download() as vm_download_info:
                    page.get_by_role("button", name="Download from VM").click()
                vm_download = vm_download_info.value
                assert vm_download.suggested_filename == "guest.bin"
                downloaded_file = tmp_path / "downloaded-guest.bin"
                vm_download.save_as(downloaded_file)
                assert downloaded_file.read_bytes() == guest_file
                assert file_reads == [0, 5, 10, 15]
                file_reads.clear()
                page.locator("#file-panel > summary").click()
                expect(page.locator("#file-download-path")).to_be_hidden()
                expect(page.get_by_role("button", name="Re-Fit Window", exact=True)).to_be_visible()
                expect(page.locator("#fit-window")).to_have_count(0)
                assert page.locator("#spice-area").bounding_box() == display_bounds
                page.get_by_role("button", name="Re-Fit Window", exact=True).focus()
                page.keyboard.press("Escape")
                expect(page.locator("#console-controls")).to_be_hidden()
                expect(page.get_by_role("button", name="Open console controls")).to_be_focused()
                pixel = page.locator("canvas").evaluate("c => Array.from(c.getContext('2d').getImageData(10,10,1,1).data)")
                assert pixel == [40, 80, 120, 255]
                page.locator("canvas").click(position={"x": 100, "y": 100})
                page.keyboard.press("a")
                assert keyboard_received.wait(3)
                assert pointer_received.wait(3)
                # Focus can leave while the pointer remains over the canvas
                # (e.g. after using DevTools or tabbing to a toolbar button).
                # Clicking must restore it without requiring a new mouseover.
                page.locator("#controls-toggle").focus()
                page.locator("canvas").click(position={"x": 100, "y": 100})
                expect(page.locator("canvas")).to_be_focused()
                page.keyboard.press("b")
                box = page.locator("canvas").bounding_box()
                page.mouse.move(box["x"] + 140, box["y"] + 120)
                page.mouse.move(box["x"] + 100, box["y"] + 100)
                seen = []
                while not any(kind == 102 and payload == struct.pack("<I", 0xb0) for kind, payload in seen):
                    seen.append(received_inputs.get(timeout=5))
                assert (101, struct.pack("<I", 0x1e)) in seen
                assert (102, struct.pack("<I", 0x9e)) in seen
                assert (101, struct.pack("<I", 0x30)) in seen
                assert (113, struct.pack("<BH", 1, 1)) in seen
                assert (114, struct.pack("<BH", 1, 0)) in seen
                motion_kind = 111 if mouse_mode == 1 else 112
                while not any(kind == motion_kind and struct.unpack_from("<ii", payload) ==
                              ((-40, -20) if mouse_mode == 1 else (100, 100)) for kind, payload in seen):
                    seen.append(received_inputs.get(timeout=5))
                # More than two ACK batches must remain responsive rather
                # than exhausting the client's mouse-motion allowance.
                for step in range(12):
                    page.mouse.move(box["x"] + 101 + step, box["y"] + 101)
                    while True:
                        kind, payload = received_inputs.get(timeout=5)
                        if kind == motion_kind:
                            break
                # Fit remains usable even if the agent is absent or ignores
                # monitor configuration. Check actual pointer coordinates on
                # the transformed surface, not only its visual dimensions.
                channel_count = len(authenticated_channels)
                page.set_viewport_size({"width": 420, "height": 360})
                fitted = """() => {
                  const canvas = document.querySelector('#spice-screen canvas');
                  if (!canvas) return false;
                  const bounds = canvas.getBoundingClientRect();
                  const area = document.querySelector('#spice-area').getBoundingClientRect();
                  return bounds.width > 0 && bounds.height > 0 &&
                    bounds.width <= area.width + 1 && bounds.height <= area.height + 1 &&
                    Math.abs(bounds.width / bounds.height - canvas.width / canvas.height) < .01;
                }"""
                page.wait_for_function(fitted)
                scaled = page.locator("canvas").bounding_box()
                assert scaled["width"] < 640
                page.mouse.click(scaled["x"] + scaled["width"] * .6,
                                 scaled["y"] + scaled["height"] * .6)
                if mouse_mode == 2:
                    positions = []
                    while True:
                        try:
                            kind, payload = received_inputs.get(timeout=5)
                        except queue.Empty:
                            pytest.fail(f"Scaled pointer positions {positions}; canvas bounds {scaled}")
                        if kind == 112:
                            x, y = struct.unpack_from("<II", payload)
                            positions.append((x, y))
                            # MouseEvent client coordinates are rounded to
                            # CSS pixels; one CSS pixel spans several guest
                            # pixels when the popup is this small.
                            if (abs(x / 640 - .6) * scaled["width"] <= 1
                                    and abs(y / 480 - .6) * scaled["height"] <= 1):
                                break
                expected_size = tuple(page.locator("#spice-area").evaluate("""e => [
                  Math.max(320, Math.floor(e.clientWidth / 8) * 8),
                  Math.max(200, Math.floor(e.clientHeight / 8) * 8)
                ]"""))
                if agent_enabled:
                    while received_resizes.get(timeout=5) != expected_size:
                        pass
                    while not received_resizes.empty():
                        received_resizes.get_nowait()
                    # An ignored request must not start a delayed loop of
                    # monitor changes that can disrupt a live guest session.
                    with pytest.raises(queue.Empty):
                        received_resizes.get(timeout=3.5)
                page.locator("#spice-screen").evaluate("e => e.style.transform = 'scale(1)'")
                page.get_by_role("button", name="Open console controls").click()
                page.locator("#network-panel > summary").click()
                expect(page.locator("#network-enabled")).not_to_be_checked()
                page.locator("#network-enabled").check()
                page.get_by_role("button", name="Re-Fit Window", exact=True).click()
                page.wait_for_function(fitted)
                page.wait_for_function("() => !document.getElementById('network-total').textContent.includes('Received 0 B') && !document.getElementById('network-total').textContent.includes('Sent 0 B')")
                expect(page.locator("#network-graph")).to_be_visible()
                for direction in ("received", "sent"):
                    points = page.locator(f"#network-graph-{direction}").get_attribute("points").split()
                    assert 2 <= len(points) <= 60
                    assert all(0 <= float(point.split(",")[1]) <= 63 for point in points)
                page.locator("#network-panel").screenshot(path=str(tmp_path / "network-graph.png"))
                assert page.evaluate("localStorage.getItem('spice-network-enabled')") == "true"
                page.locator("#network-enabled").uncheck()
                expect(page.locator("#network-readout")).to_be_hidden()
                assert page.evaluate("localStorage.getItem('spice-network-enabled')") == "false"
                if agent_enabled:
                    # A fresh session requests the current size again.
                    assert received_resizes.get(timeout=5) == expected_size
                else:
                    assert received_resizes.empty()
                assert len(authenticated_channels) >= channel_count + 3
                # Download the guest surface, not the scaled popup or drawer.
                with page.expect_download() as download_info:
                    page.get_by_role("button", name="Take screenshot", exact=True).click()
                download = download_info.value
                assert download.suggested_filename.startswith("VM-101-")
                assert download.suggested_filename.endswith("Z.png")
                screenshot_path = tmp_path / download.suggested_filename
                download.save_as(screenshot_path)
                png = screenshot_path.read_bytes()
                assert png[:8] == b"\x89PNG\r\n\x1a\n"
                assert struct.unpack(">II", png[16:24]) == (640, 480)
                screenshot_pixel = page.evaluate("""async data => {
                  const image = new Image();
                  image.src = 'data:image/png;base64,' + data;
                  await image.decode();
                  const canvas = document.createElement('canvas');
                  canvas.width = image.width;
                  canvas.height = image.height;
                  const context = canvas.getContext('2d');
                  context.drawImage(image, 0, 0);
                  return Array.from(context.getImageData(10, 10, 1, 1).data);
                }""", base64.b64encode(png).decode())
                assert screenshot_pixel == [40, 80, 120, 255]
                screenshot = page.get_by_role("button", name="Take screenshot", exact=True)
                expect(screenshot).to_be_enabled()
                clipboard_settings['screenshot'] = False
                expect(screenshot).to_be_disabled()
                clipboard_settings['screenshot'] = True
                expect(screenshot).to_be_enabled()
                page.screenshot(path=str(tmp_path / "spice-small-drawer.png"))
                page.get_by_role("button", name="Close console controls").click()
                expect(page.locator("#console-controls")).to_be_hidden()
                page.screenshot(path=str(tmp_path / "spice-small-window.png"))
                page.set_viewport_size({"width": 1100, "height": 760})
                page.wait_for_function("() => document.querySelector('canvas').getBoundingClientRect().width === 640")
                expanded_size = tuple(page.locator("#spice-area").evaluate("""e => [
                  Math.max(320, Math.floor(e.clientWidth / 8) * 8),
                  Math.max(200, Math.floor(e.clientHeight / 8) * 8)
                ]"""))
                if agent_enabled:
                    while received_resizes.get(timeout=5) != expanded_size:
                        pass
                # Clipboard is independent of the console controls. Floating
                # leaves the display alone; pinning reserves usable space.
                full_bounds = page.locator("#spice-area").bounding_box()
                page.get_by_role("button", name="Open clipboard", exact=True).click()
                expect(page.locator("#console-controls")).to_be_hidden()
                expect(page.locator("#clipboard-panel")).to_be_visible()
                expect(page.locator("#clipboard-send")).to_be_visible()
                if agent_enabled:
                    expect(page.locator("#clipboard-policy-status")).to_be_hidden()
                    expect(page.locator("#clipboard-status")).not_to_contain_text("Clipboard ready")
                else:
                    expect(page.locator("#clipboard-policy-status")).to_contain_text("SPICE guest agent with clipboard support")
                expect(page.locator("#clipboard-auto-controls")).to_be_visible()
                assert page.locator("#spice-area").bounding_box() == full_bounds
                page.get_by_role("button", name="Pin", exact=True).click()
                expect(page.locator("#clipboard-pin")).to_have_attribute("aria-pressed", "true")
                page.wait_for_function("""() => {
                  const display = document.querySelector('#spice-area').getBoundingClientRect();
                  const panel = document.querySelector('#clipboard-panel').getBoundingClientRect();
                  return display.right <= panel.left && display.width < innerWidth;
                }""")
                page.wait_for_function(fitted)
                if agent_enabled:
                    pinned_size = tuple(page.locator("#spice-area").evaluate("""e => [
                      Math.max(320, Math.floor(e.clientWidth / 8) * 8),
                      Math.max(200, Math.floor(e.clientHeight / 8) * 8)
                    ]"""))
                    while received_resizes.get(timeout=5) != pinned_size:
                        pass
                page.screenshot(path=str(tmp_path / "clipboard-pinned.png"))
                page.set_viewport_size({"width": 420, "height": 360})
                page.wait_for_function("""() => {
                  const display = document.querySelector('#spice-area').getBoundingClientRect();
                  const panel = document.querySelector('#clipboard-panel').getBoundingClientRect();
                  const canvas = document.querySelector('canvas').getBoundingClientRect();
                  return display.bottom <= panel.top && display.height > 100 &&
                    panel.height > 100 && canvas.bottom <= display.bottom + 1;
                }""")
                page.screenshot(path=str(tmp_path / "clipboard-pinned-small.png"))
                page.set_viewport_size({"width": 1100, "height": 760})
                page.get_by_role("button", name="Unpin", exact=True).click()
                assert page.locator("#spice-area").bounding_box() == full_bounds
                page.get_by_role("button", name="Close clipboard", exact=True).click()
                expect(page.get_by_role("button", name="Open clipboard", exact=True)).to_be_focused()
                page.get_by_role("button", name="Open console controls").click()
                page.get_by_role("button", name="Clipboard", exact=True).click()
                expect(page.locator("#console-controls")).to_be_hidden()
                expect(page.locator("#clipboard-panel")).to_be_visible()
                expect(page.locator("#clipboard-auto-to")).not_to_be_checked()
                expect(page.locator("#clipboard-auto-from")).not_to_be_checked()
                if agent_enabled:
                    expect(page.locator("#clipboard-send-button")).to_be_enabled()
                    expect(page.locator("#clipboard-receive")).to_have_value(guest_text)
                    # Focusing the VM must not silently read or overwrite OS clipboard.
                    assert page.evaluate("clipboardTest.reads") == 0
                    assert page.evaluate("clipboardTest.writes") == []
                    page.get_by_role("button", name="Copy to clipboard", exact=True).click()
                    assert page.evaluate("clipboardTest.writes") == [guest_text]
                    page.evaluate("text => clipboardTest.text = text", host_text)
                    page.get_by_role("button", name="Paste here", exact=True).click()
                    expect(page.locator("#clipboard-send")).to_have_value(host_text)
                    page.get_by_role("button", name="Copy to VM", exact=True).click()
                    assert received_clipboards.get(timeout=5) == host_text

                    # Independently enabled automatic sharing works with the
                    # panel closed, without echoing guest writes back to VM.
                    page.evaluate("clipboardTest.text = 'auto host ✓'")
                    page.get_by_role("switch", name="Auto-copy to VM clipboard", exact=True).check()
                    assert received_clipboards.get(timeout=5) == "auto host ✓"
                    expect(page.locator("#clipboard-receive")).to_have_value(guest_text)
                    writes_before_auto = page.evaluate("clipboardTest.writes.length")
                    page.get_by_role("switch", name="Auto-copy to my clipboard", exact=True).check()
                    page.wait_for_function("count => clipboardTest.writes.length > count", arg=writes_before_auto)
                    assert page.evaluate("clipboardTest.text") == guest_text
                    page.get_by_role("button", name="Close clipboard", exact=True).click()
                    page.evaluate("clipboardTest.text = 'changed while closed'")
                    assert received_clipboards.get(timeout=5) == "changed while closed"
                    page.wait_for_function("text => clipboardTest.text === text", arg=guest_text)
                    with pytest.raises(queue.Empty):
                        received_clipboards.get(timeout=1)
                    page.get_by_role("button", name="Open clipboard", exact=True).click()
                    page.get_by_role("switch", name="Auto-copy to VM clipboard", exact=True).uncheck()
                    page.get_by_role("switch", name="Auto-copy to my clipboard", exact=True).uncheck()

                    # A blocked automatic direction switches off and leaves
                    # manual controls available, rather than retrying prompts.
                    page.evaluate("clipboardTest.denied = true")
                    page.get_by_text("Auto-copy to VM clipboard", exact=True).click()
                    expect(page.locator("#clipboard-auto-to")).not_to_be_checked()
                    expect(page.locator("#clipboard-status")).to_contain_text("Auto-copy to VM clipboard paused")
                    expect(page.locator("#clipboard-access-help")).to_have_count(0)
                    expect(page.locator("#clipboard-status")).to_contain_text("Browser clipboard access was denied.")
                    page.get_by_text("Auto-copy to my clipboard", exact=True).click()
                    expect(page.locator("#clipboard-auto-from")).not_to_be_checked()
                    expect(page.locator("#clipboard-status")).to_contain_text("Auto-copy to my clipboard paused")

                    # Denied API access still allows manual paste/copy via text areas.
                    page.evaluate("clipboardTest.denied = true")
                    page.get_by_role("button", name="Paste here", exact=True).click()
                    expect(page.locator("#clipboard-status")).to_contain_text("Paste into the text box")
                    page.locator("#clipboard-send").fill("manual paste\nUnicode ✓")
                    page.get_by_role("button", name="Copy to VM", exact=True).click()
                    assert received_clipboards.get(timeout=5) == "manual paste\nUnicode ✓"
                    expect(page.locator("#clipboard-receive")).to_have_value(guest_text)
                    page.get_by_role("button", name="Copy to clipboard", exact=True).click()
                    expect(page.locator("#clipboard-status")).to_contain_text("VM text is selected")
                    assert page.locator("#clipboard-receive").evaluate("e => e.selectionEnd - e.selectionStart") == len(guest_text.encode('utf-16-le')) // 2

                    # Empty text is a valid clipboard update, not a missing value.
                    page.locator("#clipboard-send").fill("")
                    page.get_by_role("button", name="Copy to VM", exact=True).click()
                    assert received_clipboards.get(timeout=5) == ""
                    page.locator("#clipboard-send").fill("é" * (512 * 1024 + 1))
                    page.get_by_role("button", name="Copy to VM", exact=True).click()
                    expect(page.locator("#clipboard-status")).to_contain_text("limited to 1 MiB")
                    expect(page.locator("#clipboard-panel")).to_have_attribute("data-error", "true")
                    page.get_by_role("button", name="Close clipboard", exact=True).click()
                    expect(page.locator("#clipboard-toggle")).to_have_attribute(
                        "aria-label", "Open clipboard — attention needed")
                    expect(page.locator("#clipboard-status")).to_be_hidden()
                    page.locator("#clipboard-toggle").click()
                    page.locator("#clipboard-send").fill("draft cleared on disconnect")
                else:
                    expect(page.locator("#clipboard-send-button")).to_be_disabled()
                    expect(page.locator("#clipboard-copy")).to_be_disabled()
                    expect(page.locator("#clipboard-auto-to")).to_be_disabled()
                    expect(page.locator("#clipboard-auto-from")).to_be_disabled()
                    expect(page.locator("#clipboard-status")).to_contain_text("SPICE guest agent")
                page.screenshot(path=str(tmp_path / "spice-connected.png"))
                if agent_enabled:
                    if not clipboard_selection:
                        guest_clipboard = "x" * (2 * 1024 * 1024 + 100)
                        clipboard_settings.update(clipboard_to_vm_limit=2000, clipboard_from_vm_limit=2000,
                                                  clipboard_to_vm_reset="limited-test", clipboard_from_vm_reset="limited-test")
                        expect(page.locator("#clipboard-remaining")).to_contain_text("0 / 2,000")
                        expect(page.locator("#clipboard-auto-to")).to_be_disabled()
                        rows = page.locator("#clipboard-remaining tbody tr")
                        send = page.get_by_role("button", name="Copy to VM", exact=True)
                        page.locator("#clipboard-send").fill("Text for Windows")
                        clipboard_request_ready.clear()
                        repeat_clipboard_request.set()
                        try:
                            send.click()
                            expect(rows.nth(0)).to_contain_text("16 / 2,000")
                            expect(send).to_be_disabled()
                            assert received_clipboards.empty()
                        finally:
                            clipboard_request_ready.set()
                        assert received_clipboards.get(timeout=5) == "Text for Windows"
                        assert received_clipboards.get(timeout=5) == "Text for Windows"
                        receive = page.get_by_role("button", name="Get VM text", exact=True)
                        expect(receive).to_be_enabled()
                        expect(page.locator("#clipboard-receive")).to_have_value("")
                        receive.click()
                        expect(page.locator("#clipboard-status")).to_contain_text("Requesting text")
                        expect(receive).to_be_enabled(timeout=10000)
                        expect(page.locator("canvas")).to_be_visible()
                        expect(page.locator("#clipboard-remaining tbody tr").nth(1)).to_contain_text("0 / 2,000")
                        guest_clipboard = "Text from Windows"
                        receive.click()
                        expect(page.locator("#clipboard-receive")).to_have_value(guest_clipboard)
                        expect(rows.nth(0)).to_contain_text("16 / 2,000")
                        expect(rows.nth(1)).to_contain_text("17 / 2,000")
                        expect(send).to_be_enabled(timeout=8000)
                        page.locator("#clipboard-send").fill("😀" * 1985)
                        expect(send).to_be_disabled()
                        expect(page.locator("#clipboard-status")).not_to_contain_text("characters remain")
                        expect(page.locator("#controls-alert")).to_be_hidden()
                        page.locator("#clipboard-send").fill("😀" * 1984)
                        expect(send).to_be_enabled()
                        page.locator("#clipboard-send").fill("draft cleared on disconnect")
                        clipboard_settings.clear()
                        guest_clipboard = guest_text
                    clipboard_settings.update(clipboard_to_vm=False, clipboard_from_vm=False)
                    expect(page.locator("#clipboard-policy-status")).to_contain_text("Client → VM clipboard is disabled by this VM’s settings.")
                    expect(page.locator("#clipboard-policy-status")).to_contain_text("VM → client clipboard is disabled by this VM’s settings.")
                    expect(page.locator("#clipboard-send-button")).to_be_disabled()
                    expect(page.locator("#clipboard-receive-button")).to_be_disabled()
                    page.screenshot(path=str(tmp_path / "clipboard-disabled.png"))
                    clipboard_settings.clear()
                    expect(page.locator("#clipboard-policy-status")).to_be_hidden()
                    expect(page.locator("#clipboard-send-button")).to_be_enabled()
                    page.evaluate("clipboardTest.pending = true")
                    page.get_by_role("button", name="Paste here", exact=True).click()
                page.locator("canvas").evaluate("c => c.sc.ws.close()")
                expect(page.locator("#status")).to_contain_text("Connection lost")
                expect(page.locator("canvas")).to_have_count(0)
                expect(page.locator("#take-screenshot")).to_be_disabled()
                expect(page.locator("#clipboard-send")).to_have_value("")
                expect(page.locator("#clipboard-receive")).to_have_value("")
                expect(page.locator("#clipboard-copy")).to_be_disabled()
                expect(page.locator("#clipboard-auto-to")).not_to_be_checked()
                expect(page.locator("#clipboard-auto-from")).not_to_be_checked()
                expect(page.locator("#clipboard-auto-to")).to_be_disabled()
                if agent_enabled:
                    page.evaluate("clipboardTest.resolve('late clipboard value')")
                    expect(page.locator("#clipboard-send")).to_have_value("")
                page.get_by_role("button", name="Close clipboard", exact=True).click()
                page.get_by_role("button", name="Open console controls").click()
                page.get_by_role("button", name="Re-Fit Window", exact=True).click()
                expect(page.locator("canvas")).to_be_visible(timeout=15000)
                expect(page.locator("#controls-alert")).to_be_hidden()
                assert len(authenticated_channels) >= 6
                page.get_by_role("button", name="Ctrl+Alt+Del", exact=True).click()
                expect(page.get_by_role("link", name="Use noVNC")).to_be_visible()
                page.get_by_role("button", name="Close console controls").click()
                page.locator("canvas").evaluate("c => c.sc.ws.close()")
                expect(page.locator("#console-controls")).to_be_hidden()
                expect(page.locator("#status")).to_contain_text("Connection lost")
                expect(page.locator("#controls-alert")).to_be_visible()
                expect(page.locator("#controls-toggle")).to_have_attribute("data-error", "true")
                expect(page.locator("#display-notice")).to_be_hidden()
                vm_state["status"] = "stopped"
                # Safari exposes readText/writeText but cannot grant persistent
                # access. Explain this before users try automatic sharing.
                page.add_init_script("Object.defineProperty(navigator, 'userAgent', {value: 'Mozilla/5.0 Version/18.0 Safari/605.1.15'})")
                page.reload()
                page.locator("#clipboard-toggle").click()
                expect(page.locator("#clipboard-access-help")).to_have_count(0)
                expect(page.locator("#clipboard-auto-controls")).to_be_hidden()
                expect(page.get_by_role("switch", name="Auto-copy to VM clipboard", exact=True)).to_have_count(0)
                expect(page.get_by_role("switch", name="Auto-copy to my clipboard", exact=True)).to_have_count(0)
                expect(page.get_by_role("button", name="Paste here", exact=True)).to_be_visible()
                expect(page.get_by_role("button", name="Copy to clipboard", exact=True)).to_be_visible()
                page.get_by_role("button", name="Close clipboard", exact=True).click()
                expect(page.locator("#display-notice")).to_have_text(
                    "This machine is off. Click Start VM in the controls drawer to start it.")
                expect(page.locator("#display-notice")).to_be_visible()
                expect(page.locator("#controls-alert")).to_be_visible()
                expect(page.locator("#controls-toggle")).to_have_attribute("aria-label", "Open console controls — attention needed")
                expect(page.locator("#console-controls")).to_be_hidden()
                page.screenshot(path=str(tmp_path / "spice-vm-off.png"))
                page.get_by_role("button", name="Open console controls").click()
                page.clock.install()
                for label, status_text in [("Start VM", "VM started."), ("Restart VM", "VM restarted.")]:
                    channel_count = len(authenticated_channels)
                    action_count = len(power_actions)
                    page.get_by_role("button", name=label, exact=True).click()
                    expect(page.get_by_role("dialog", name=f"{label}?")).to_be_visible()
                    expect(page.locator("#power-confirm-message")).to_have_text(
                        f"{label.split()[0]}ing the VM can take at least 60 seconds. Continue?")
                    assert len(power_actions) == action_count
                    page.screenshot(path=str(tmp_path / "spice-power-confirm.png"))
                    page.get_by_role("button", name="Cancel", exact=True).click()
                    expect(page.locator("#power-confirm")).to_be_hidden()
                    expect(page.get_by_role("button", name=label, exact=True)).to_be_enabled()
                    expect(page.locator("#power-cooldown")).to_be_hidden()
                    assert len(power_actions) == action_count
                    page.get_by_role("button", name=label, exact=True).click()
                    page.locator("#power-confirm-submit").click()
                    expect(page.get_by_role("button", name="Start VM", exact=True)).to_be_disabled()
                    expect(page.get_by_role("button", name="Restart VM", exact=True)).to_be_disabled()
                    expect(page.locator("#power-status")).to_have_text(status_text, timeout=10000)
                    if label == "Start VM":
                        expect(page.locator("#status")).to_contain_text("Waiting for the VM to come online")
                        page.clock.fast_forward(2000)
                    expect(page.locator("canvas")).to_be_visible(timeout=15000)
                    expect(page.locator("#status")).to_contain_text("Connected")
                    expect(page.locator("#clipboard-auto-to")).to_be_disabled()
                    expect(page.locator("#clipboard-auto-from")).to_be_disabled()
                    expect(page.locator("#display-notice")).to_be_hidden()
                    expect(page.locator("#controls-alert")).to_be_hidden()
                    page.wait_for_function("document.querySelector('canvas')?.sc?.inputs?.state === 'ready'", timeout=5000)
                    assert len(authenticated_channels) >= channel_count + 3
                    # Task completion must not end the shared cooldown early.
                    expect(page.get_by_role("button", name="Start VM", exact=True)).to_be_disabled()
                    expect(page.get_by_role("button", name="Restart VM", exact=True)).to_be_disabled()
                    expect(page.locator("#power-cooldown")).to_be_visible()
                    page.screenshot(path=str(tmp_path / "spice-power-cooldown.png"))
                    page.clock.fast_forward(10000)
                    expect(page.get_by_role("button", name="Start VM", exact=True)).to_be_enabled()
                    expect(page.get_by_role("button", name="Restart VM", exact=True)).to_be_enabled()
                    expect(page.locator("#power-cooldown")).to_be_hidden()
                assert power_actions == ["start", "reboot"]
                vm_state["deny_power"] = True
                page.get_by_role("button", name="Restart VM", exact=True).click()
                page.locator("#power-confirm-submit").click()
                expect(page.locator("#power-status")).to_contain_text("VM.PowerMgmt")
                expect(page.locator("#controls-alert")).to_be_visible()
                page.get_by_role("button", name="Close console controls").click()
                expect(page.locator("#controls-alert")).to_be_visible()
                page.get_by_role("button", name="Open console controls").click()
                expect(page.get_by_role("button", name="Restart VM", exact=True)).to_be_disabled()
                page.clock.fast_forward(10000)
                expect(page.get_by_role("button", name="Restart VM", exact=True)).to_be_enabled()
                expect(page.locator("canvas")).to_be_visible()
                assert not errors
                assert not failures
                browser.close()
        finally:
            http.shutdown()
            bridge.stop()
            proxy.shutdown()
