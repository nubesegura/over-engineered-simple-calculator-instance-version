# One line per change of a `terragrunt show -json` plan: actions, address and type, nothing else. A line starting with
# BLOCKED stops the run: a deployment may not delete, replace or forget; a destroy ($destroy) may only delete.
if (.format_version | type) != "string" then error("not a plan") else . end
| (.resource_changes // [])[]
| .change.actions as $a
| select($a != ["no-op"] and $a != ["read"])
| (if $destroy then $a != ["delete"] else ($a | index("delete") != null or index("forget") != null) end) as $blocked
| (if $blocked then "BLOCKED " else "" end) + "\($a | join("+")) \(.address) \(.type)"
