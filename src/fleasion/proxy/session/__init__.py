"""The sessions every intercepted connection runs, and the features they apply.

A session reads one request at a time, lets each feature prepare or answer
it, forwards whatever remains to Roblox, and lets the features rewrite the
response before it goes back to the client. HTTP/2 streams run through the
same features by way of the HTTP/2 bridge.
"""
