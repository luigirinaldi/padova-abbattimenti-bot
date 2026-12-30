# Yearly rollover

Early in the year the Comune moves last year's notices to an archive page. The daily run then fails, because stored rows are gone from the current page. To fix it, using the `data` workspace next to this folder:

1. Find the new archive page on the Comune's site and add it to `PAGES` in `init.sh`. Don't guess the address: 2025's ends in `-0`.
2. Get the notices' folders of the `data` branch, some of which have trees added by hand, then rebuild the database:
   ```sh
   jj git fetch
   (cd ../data && jj new data@origin)
   mkdir -p data && cp -r ../data/notices data/
   ./init.sh
   ```
   If that workspace doesn't exist, replace the second line with `jj workspace add ../data -r data@origin`.

   `init.sh` announces nothing, so check its output for notices of the new year and post those by hand.
3. Replace the files on the `data` branch:
   ```sh
   cp -r data/fellings.db data/notices ../data/
   cd ../data
   jj config set --workspace snapshot.max-new-file-size 20MiB   # jj skips new files over 1 MiB, and some PDFs are larger
   jj describe -m "Rebuild the data"
   jj bookmark set data -r @
   jj git push -b data
   ```
4. Start the workflow by hand from the Actions tab and check that it passes.
