import json

import pandas as pd
from cmdstanpy import CmdStanModel


model = CmdStanModel(stan_file='regression.stan')

fit = model.sample(data='regression.json')

# shared across all stations
GLOBALS = ['sigma']
print(fit.summary().loc[GLOBALS])

global_means = {name: float(fit.stan_variable(name).mean()) for name in GLOBALS}
global_means['nu'] = 3.0  # fixed in transformed data, not sampled
with open('global_params.json', 'w') as f:
    json.dump(global_means, f, indent=2)

# each station's intercept (alpha, seconds) and slope (beta)
with open('station_lookup.json') as f:
    saved = json.load(f)

station_ids = [saved[str(stan_index)] for stan_index in range(1, len(saved) + 1)]

per_station = pd.DataFrame({
    'alpha': fit.stan_variable('alpha').mean(axis=0),
    'beta':  fit.stan_variable('beta').mean(axis=0),
}, index=station_ids)
per_station.to_csv('station_params.csv')
