"""Selectors for the English Instagram web composer."""

CREATE_DIRECT_URL = "https://www.instagram.com/create/select/"
CREATE_FILE_INPUT = (
    'input[type="file"][accept*="image"], input[type="file"][accept*="video"], '
    'form[role="presentation"] input[type="file"]'
)
CAPTION_TEXTAREA_ALTERNATIVES = [
    'textarea[aria-label^="Write a caption" i]',
    'textarea[placeholder^="Write a caption" i]',
    '[contenteditable="true"][aria-label^="Write a caption" i]',
    '[contenteditable="true"][aria-label="Caption" i]',
]
POST_SHARED_TEXT_ALTERNATIVES = (
    "Your post has been shared.",
    "Your reel has been shared.",
    "Your photo has been shared.",
    "Reel shared.",
)
