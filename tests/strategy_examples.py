"""Original algorithm scenarios, used only by regression tests."""

SEEDS = [
    ("Conservadora — tendência", "trend", 5, "0.15", "0.75", 1, "1.5", "2"),
    ("Moderada — reversão", "bands", 5, "0.25", "1", 1, "1.5", "1.5"),
    ("Moderada — rompimento", "channel20", 5, "0.35", "1.25", 2, "1.5", "2"),
    ("Agressiva — abertura", "opening", 1, "0.50", "1.50", 2, "1", "2"),
    ("Agressiva — cruzamento", "cross", 1, "0.65", "2", 3, "1", "1.5"),
    ("Muito agressiva — rompimento", "channel10", 1, "0.90", "2.50", 4, "1", "1.5"),
]

