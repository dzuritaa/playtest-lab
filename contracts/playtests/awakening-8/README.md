# Awakening 8 · alignment-10

Unity 0.12.0 keeps the v7 event shapes and adds `page_opened`: the narrative page (`page`), its region, the Influence held, the choices offered and the ones the player could pay (`legal`, always a subset of `choices`). The game sends this event each time a page becomes current. An empty `legal` list means the player could afford none of the offered choices. A missing action may reflect incomplete capture. It does not establish that a player ignored the page.

The action list adds the choices of the pact, the sleepless ward and the census. A choice can spend Influence and followers at once. Only `alignment-10` runs use this adapter; `alignment-8` and `alignment-9` stay on [awakening-7](../awakening-7/).
