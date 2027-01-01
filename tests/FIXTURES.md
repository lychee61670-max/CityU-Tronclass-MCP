# Identity fixtures

Use generated values for identity, booking, and account tests. Do not copy
live student records, phone numbers, credentials, or browser responses.

The identity fixtures refreshed for 0.9.9 use these conventions.

- Generate the numeric part of each school-style identifier from a small test
  counter, left-padded with zeroes to preserve the required field width. Keep
  the prefix type and case. Use the same value in HTML, filenames, URL path
  segments, mock responses, and assertions about that identity.
- Compare the first three and last two characters when checking masked
  accounts. Different people may have identical masked labels. Keep a
  collision in the examples so a mask cannot serve as an account key.
- Use reserved mail domains such as `.invalid` for contact data. A deliberate
  URL userinfo rejection test needs a synthetic user and password followed by
  a host the parser would otherwise accept.
- Use short invented names and zero-padded numeric examples for telephone
  fields. Preserve distinct people in multi-occupant rooms and keep the
  negative assertions that verify those values are removed.

Pass constructed responses to a mock transport. The test suite does not
require campus access, a live session, or credentials.
