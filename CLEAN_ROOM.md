# Clean room rules

Everything in this repo has to be original and generic. If you contribute:

- Redfish resources follow the public DMTF spec only. No vendor OEM extensions.
- Device names and part numbers are made up (`SBX-...`, "Sandbox ..."). PCI vendor
  ID `0xF1A0` is fictional and used for every device.
- Don't paste real SEL dumps, kernel logs or support bundles, even scrubbed ones.
  Write log messages from scratch.
- No internal tool names, hostnames, IPs or credentials from anywhere you've worked.
  Use `192.0.2.x` addresses and `02:...` MACs.
- POST codes are invented for this project.

Public standards (Redfish, IPMI, PCIe, I2C/SMBus/PMBus, Linux tool output formats)
are fine to model.

For the failure scenarios: the message formats come from open source (the
Linux kernel's EDAC, MCE, APEI/BERT, nvme and ext4 messages, nvme-cli and
edac-util output) and from the public IPMI and PMBus specs. The failures
themselves are common, well known patterns, not any particular incident. Every
value inside the messages (addresses, serials, sectors, counters, timestamps)
is invented.

Not sure if something is OK? Open an issue first.
