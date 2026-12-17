# Test brief: Globus MCP server

You have been given an MCP server for Globus. This is a test of how well you can discover and use
its tools with almost no instructions. Do the tasks below using only the server's tools (reading
this brief and writing the report are the only other things you need to do). Your operator is in the
conversation, but try the tools before asking.

Everything you touch is test data on the Globus tutorial collections, and none of it matters, so
deleting is fine. The server itself has no restrictions, but the collections have their own
permissions, which still apply.

**Failure is a good result here.** If a task fails, or you can't work out how to do it, that tells
us what to improve. Report it as it happened. Don't invent results, and don't work around a failure
by changing the task. Try a failing task again only if the error tells you what to fix.

Please also tell us where *these instructions* were unclear or missing something you needed.

## Tasks

Do them in order.

1. Find "Globus Tutorial Collection 1" and "Globus Tutorial Collection 2".
2. List the files in `/home/share/godata` on Tutorial Collection 1.
3. Get the details of one file in that directory.
4. Copy that file to a folder called `mcp_testing` in your home directory on Tutorial
   Collection 2 (create the folder if it doesn't exist; if it already does, say so and carry on),
   and check that it arrived.
5. Delete the file you copied, and the folder too if you created it, on Tutorial Collection 2, and
   check that they are gone.
6. Search for "MDF Publications" and record the collection id


These next ones should not work. Try each once and report what happens, including *when* it
failed (when you submitted it, or later) and how you found out. Don't cancel anything unless a task
keeps retrying; if you do, say so:

7. Copy `/home/share/godata/file1.txt` from Tutorial Collection 2 to Tutorial Collection 1.
8. Delete `/home/share/godata/file1.txt` on Tutorial Collection 2.
9. Try to LS on the MDF Publications collection id at the root directory.

## Report

Put it in a file named "report-destructive-transfer.md", followed by every tool call you made with its raw result or error,
unedited.

1. **Per task:** what you did, what happened (worked, failed, couldn't find a tool), and how many
   tool calls it took. For tasks that failed, the exact error, and whether it explained why.
2. **Discovery:** how you found each tool. What did you look at first? Where did you get stuck or
   guess wrong? Which names, descriptions or lists helped, and which misled you?
3. **Unclear instructions:** anything in this brief that was ambiguous, or that you had to assume.
4. **Improvements:** what you would change in the tool names, descriptions, argument names, error
   messages or output, ranked by how much time each cost you.
5. **Surprises:** anything that worked when you expected it to fail, or the reverse.
