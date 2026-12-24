"""Working in web pages: a browser window of Chaser's own, or the person's Chrome when they switch that on.

- `rules.py`  which sites Chaser may use, and which kinds of press always ask first
- `link.py`   the connection to the browser, with nothing but the standard library
- `driver.py` one tab per task: open, read, press, type, go back, hand back
- `tools.py`  the same as tools for the agent loop, each saying in plain words what it's about to do
- `page.js`   runs beside the page, out of its reach: reads it, marks it and notices when the person takes over
"""
