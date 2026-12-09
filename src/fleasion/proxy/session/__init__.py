"""The HTTP/1 session every intercepted connection runs, and the features it applies.

A session reads one request at a time, lets each feature prepare or answer
it, forwards whatever remains to Roblox, and lets the features rewrite the
response before it goes back to the client.
"""
