# DX Store on the Wi-Fi (port 5770)

Phones and PCs on the server's Wi-Fi open **http://<server Wi-Fi IP>:5770**. For example, http://192.168.100.15:5770.

`wifi_door.py` listens on port 5770 and passes each request to the DX Store app that already runs on the server. It goes to `127.0.0.1:<PORT from backend/.env>`, or 5001 when `.env` has no PORT. It does not start a second copy of the app. It uses the Python standard library only.

## On the server (once)

1. `git pull` in the DX_Store folder.
2. Test it by hand:

   ```
   python3 tools/wifi-door/wifi_door.py
   ```

   Then, in another shell:

   ```
   curl http://192.168.100.15:5770/api/v1/health
   ```

   This should return `{"success": true, ...}`. Stop the test with Ctrl+C.
3. Keep it running after reboots:
   - copy `tools/wifi-door/dx-wifi-door.service` to `/etc/systemd/system/`;
   - set `User` to the backend's user, and fix the two paths;
   - run `sudo systemctl daemon-reload && sudo systemctl enable --now dx-wifi-door`.
4. If a firewall is on, open the port to the Wi-Fi only:

   ```
   sudo ufw allow from 192.168.100.0/24 to any port 5770 proto tcp
   ```

## Settings (environment)

| Name | Default | What |
|---|---|---|
| `WIFI_DOOR_PORT` | 5770 | Port the door listens on |
| `WIFI_DOOR_BIND` | 0.0.0.0 | Address the door listens on. Set the Wi-Fi IP to listen there only |
| `DX_TARGET_HOST` | 127.0.0.1 | Where the app runs |
| `DX_TARGET_PORT` | PORT in `backend/.env`, else 5001 | The app's port |

## Notes

- It is plain HTTP. The app marks the login cookie Secure only on HTTPS, so sign-in works.
- Each Wi-Fi user's own address is passed on (X-Forwarded-For) for the login-attempt limit.
- The Cloudflare site https://digi-store.dxtbdi.com is not touched.
