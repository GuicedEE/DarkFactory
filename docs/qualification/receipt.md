# Verify a delivery receipt

Compare the commit ID in the delivery receipt with the current commit ID on the intended remote branch. If they match, treat the delivery as complete and skip the push. If they differ, stop and have the discrepancy reviewed before pushing.
