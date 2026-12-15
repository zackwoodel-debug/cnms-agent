"""Expert mode: cited answers from local documents, reviewed by a separate checker role.

Nothing here imports agent_core.tools, hardware or agent, so Expert mode cannot
reach an instrument. Only ingest.py (the operator's index command) starts a
program (pdftotext) or writes a file.
"""
