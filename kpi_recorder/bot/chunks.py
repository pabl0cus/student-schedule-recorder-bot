"""Split formatted messages at UTF-16 boundaries without losing text or entities."""


def split_payload(payload: dict, limit: int = 4096) -> list[dict]:
    text = payload["text"]
    if len(text.encode("utf-16-le")) // 2 <= limit:
        return [payload]
    pieces, start, units = [], 0, 0
    for index, char in enumerate(text):
        width = len(char.encode("utf-16-le")) // 2
        if units + width > limit:
            pieces.append(text[start:index])
            start, units = index, 0
        units += width
    pieces.append(text[start:])
    result, offset = [], 0
    for index, piece in enumerate(pieces):
        end = offset + len(piece.encode("utf-16-le")) // 2
        part = {
            key: value for key, value in payload.items() if key not in ("text", "entities", "reply_markup")
        }
        part["text"] = piece
        entities = []
        for entity in payload.get("entities", []):
            begin = max(offset, entity["offset"])
            stop = min(end, entity["offset"] + entity["length"])
            if begin < stop:
                # A custom emoji must remain whole. Ordinary text keeps its fallback glyph.
                if entity["type"] == "custom_emoji" and stop - begin != entity["length"]:
                    continue
                adjusted = {**entity, "offset": begin - offset, "length": stop - begin}
                if entity["type"] == "url" and stop - begin != entity["length"]:
                    original = text.encode("utf-16-le")
                    url = original[entity["offset"] * 2 : (entity["offset"] + entity["length"]) * 2].decode(
                        "utf-16-le"
                    )
                    adjusted.update(type="text_link", url=url)
                entities.append(adjusted)
        if entities:
            part["entities"] = entities
        if index == len(pieces) - 1 and "reply_markup" in payload:
            part["reply_markup"] = payload["reply_markup"]
        result.append(part)
        offset = end
    return result
