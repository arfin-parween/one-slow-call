# Address validation API (vendor docs, excerpt)

Base URL: given to each environment as ADDRESS_URL.

    POST {ADDRESS_URL}/v1/validate
    {"line1": "12 MI Road", "city": "Jaipur", "pincode": "302001"}

    200 {"valid": true, "normalized": {"line1": "12, M.I. Road", "city": "Jaipur", "pincode": "302001"}, "deliverable": true}
    200 {"valid": false, "reason": "pincode does not match city"}

Typical latency 150 ms. Status page: 99.5% monthly uptime.
