# Yearly rollover

Early in the year the Comune moves last year's notices to an archive page. The daily run then fails, because stored rows are gone from the current page. To fix it:

1. Find the new archive page on the Comune's site and add it to `PAGES` in `init.sh`. Don't guess the address: 2025's ends in `-0`.
2. Run `./init.sh`. It announces nothing, so check its output for notices of the new year and post those by hand.
3. Replace `fellings.db` on the `data` branch, using the `data` workspace next to this folder:
   ```sh
   jj git fetch
   (cd ../data && jj new data@origin)
   cp data/fellings.db ../data/
   cd ../data
   jj describe -m "Rebuild fellings.db"
   jj bookmark set data -r @
   jj git push -b data
   ```
   If that workspace doesn't exist, replace the second line with `jj workspace add ../data -r data@origin`.
4. Start the workflow by hand from the Actions tab and check that it passes.
