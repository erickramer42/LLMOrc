"""A path's layer and the layer's note, by the default profile (ADR-0016)."""

from llmorch import profiles


def identify_layer(file_path: str) -> str:
    """The layer of a path, a diff header or a comment line naming one:
    the first of the profile's layers with a pattern found in it, or the
    fallback ('unknown' for Havne)."""
    return profiles.load().layer_of(file_path).name


def get_layer_constraints(layer: str) -> str:
    """The note the transcript carries for a layer."""
    return profiles.load().note(layer)
