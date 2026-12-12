data {
  int<lower=1> N;
  int<lower=1> S;                          // stations
  vector[N] x;
  vector[N] y;
  array[N] int<lower=1, upper=S> station;
}

transformed data {
  real nu = 3;                             // fixed, not estimated
}

parameters {
  vector<lower=0>[S] alpha;
  vector<lower=0>[S] beta;
  real<lower=0> sigma;
}

model {
  log(y) ~ student_t(nu, log(alpha[station] + beta[station] .* x), sigma);
}
