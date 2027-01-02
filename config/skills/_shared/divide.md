# Dividing a request

Divide only when the request, or a file it points to, already shows two or more parts (not parts you would have to find by reading code or by diagnosis) and every part
- changes files no other part changes,
- is proven by a short check of its own, and
- is large: give each its size, the lines of code and tests you expect it to write or change (parts under about 2,000 lines do not pay).
A fix, a diagnosis, or steps that each need the last one's answer: do them yourself, in order.

Before any edit:
1. Write what the parts share as decisions: each name, format or call that one makes and another uses, exact enough to build against.
2. Write the plan as JSON in your temporary folder (`goal.py plan --form`): the user's words verbatim, the decisions and the parts. Parts delivered together say `"lands": false`; one last part needs them all, runs the long checks once on the whole and delivers it (`true` by project policy, `"pr"` as an open pull request, `false` on its branch).
3. Run `python3 _shared/goal.py plan <file>` and do what it answers. Only if the user's own words ask for parallel work, add `--asked`: sizes then do not decide. Edit no file of a running part.

Then `goal.py status --wait`, in the background if your CLI reports its end. The user's new words: `goal.py tell --owner "<their words>"`, then `plan` again with the parts they change. Plan fewer parts when two have each needed the other's files. Once the joining part runs, divide nothing further.
