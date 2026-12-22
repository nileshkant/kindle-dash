# Security

Found a hole? Please report it privately: on GitHub, open the **Security** tab and choose **Report a vulnerability**. Do not open a public issue.

What the server does to protect you is described under [Privacy](README.md#privacy). In short:

- API keys and calendar addresses are never sent back to the browser, and the settings file is readable only by your user.
- Requests from other websites are refused.
- Reaching the server from the internet requires `KD_TOKEN`.
- The Kindle plugin checks HTTPS certificates. At home it normally uses plain HTTP, protected only by your Wi-Fi password.
