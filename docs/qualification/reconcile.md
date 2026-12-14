# Verify before retrying the push

Check the destination branch’s current remote commit against the commit you expected before the interrupted push. Recompute the digest of the exact file you intend to push using the same hash algorithm and compare it with the approved digest. Stop if either value differs, and retry only if both match.
