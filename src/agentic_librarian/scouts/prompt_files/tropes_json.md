---
version: 1
---

        Identify the top 5-10 literary tropes, narrative patterns, or character archetypes for the book:
        Title: {title}
        Author: {author}

        For each trope, provide:
        - trope_name: (standard name, e.g., 'The Chosen One', 'Found Family')
        - description: (general definition of the trope)
        - relevance_score: (float 0.0-1.0 indicating how central it is to this specific book)
        - justification: (how this trope manifests in this specific book)

        CRITICAL: Focus on narrative devices and archetypes. Avoid broad genres (Fantasy, Sci-Fi) or simple moods.
        If you cannot verify that this book actually exists, return {"tropes": []}.
        Return ONLY a raw JSON object with a 'tropes' key containing a list of these trope objects.
        