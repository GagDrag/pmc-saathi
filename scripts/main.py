from fastapi import FastAPI

import pmc_api

app = FastAPI(title="PMC Care API")
pmc_api.install(app)
