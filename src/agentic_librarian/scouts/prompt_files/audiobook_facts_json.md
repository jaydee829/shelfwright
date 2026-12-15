---
version: 1
---

        Find the official audiobook duration and narrators for:
        Title: {title}
        Author: {author}

        Return ONLY a raw JSON object with:
        - title (string)
        - narrators (list of strings)
        - audio_minutes (int)

        CRITICAL: Use the provided search results to verify these facts.
        If the information is not definitively found, return an empty object {}.
        DO NOT guess or provide info from your internal memory if it is not verified by search.
        