# LINE is read from its local database through an unlicensed upstream, and joins the archive

ADR-0002 assumed that LINE's encrypted message store left GUI automation as the only local option. That premise no longer holds: [yung13yubabie/line-summary](https://github.com/yung13yubabie/line-summary) reads the database key from the running LINE Desktop process with read-only memory access (no injection, no writes), the same class of method as the WeChat upstream, and opens the wxSQLite3 (`aes128cbc`) database read-only. Checked against LINE Desktop 26.6 at upstream commit `52bbec9`. The decision: the LINE reader uses that upstream only for key extraction and opening the encrypted database, owns every query and classification itself, and merges what it reads into the archive like the Teams reader (ADR-0006).

## Considered Options

- **GUI automation (ADR-0002 path)** — rejected. It occupies the computer while running and cannot run in the background; a clean read-only path now exists.
- **Wait for the upstream to publish a license before depending on it** — rejected by the owner. The upstream has no LICENSE file and a request for permission is open there. This repo does not copy or vendor its code; it pins it by commit as an installed dependency, so the code reaches only the user's own machine. The upstream is not an installable package, so the pin points at a fork that adds only packaging metadata, as with `wechat-cli`. That fork belongs to a collaborator (`Tian48/line-summary`) rather than the owner, which the owner accepted; as with every pin, it moves only after the new code has been reviewed.
- **Reimplement key extraction from the published facts** — rejected, it amounts to reverse engineering LINE ourselves.
- **Use the upstream's MCP server, or its query layer** — rejected. The MCP layer adds a chat allowlist and output quotas that contradict ADR-0001, and on LINE 26.6 its classification is already wrong (official accounts go undetected, OpenChat threads appear as unknown chats).
- **Read LINE live without an archive, like WeChat** — rejected. LINE does not guarantee that history comes back after a computer replacement, so preservation is needed.

## Consequences

- ADR-0002 still governs any future GUI automation; only its LINE premise is obsolete.
- The decryption key is cached encrypted with DPAPI in the user data folder and the process memory is scanned again only when the cached key fails, so LINE must be running only for that rescan.
- Each refresh copies the database and its WAL into the run's temporary directory and reads the copy, like the WeChat reader.
- Official accounts are archived like any other conversation and filtered out only at output, so changing the allow list loses no history.
- If the upstream disappears or relicenses, the pinned commit still installs from any existing copy; the part we depend on is small (key scan and cipher parameters).
