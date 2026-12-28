// A vocal tract as 40 lumped tube sections (80 states), GitLab issues 3 and 4.
model VocalTract
  constant Real pi = 3.141592653589793;
  parameter Integer N = 40;
  parameter Integer K = 30 "section with the flow separation loss";
  parameter Real len = 0.175;
  parameter Real rho = 1.14;
  parameter Real c = 350;
  parameter Real mu = 1.86e-5;
  parameter Real jaw = 1.0;
  parameter Real tonguePos = 0.25;
  parameter Real tongueHeight = 0.8;
  parameter Real lipAperture = 1.6;
  parameter Real lipLength = 0.1;
  parameter Real f0 = 120;
  parameter Real Ug = 3e-4;
  parameter Real openQ = 0.4;
  parameter Real closeQ = 0.16;
  final parameter Real dx = len / N;
  final parameter Real A0 = 3e-4;
  final parameter Real Amin = 5e-6;
  final parameter Real sigma = 0.12;
  final parameter Real A[N] = {max(if (i - 0.5) / N > 1 - lipLength
      then A0 * lipAperture * (0.3 + 0.7 * jaw)
      else A0 * (1 - 0.97 * tongueHeight * exp(-(((i - 0.5) / N - tonguePos)^2) / (2 * sigma^2)))
           * (if (i - 0.5) / N > 0.4 then 0.4 + 1.2 * jaw else 1.0), Amin) for i in 1:N};
  final parameter Real Cs[N] = {A[i] * dx / (rho * c^2) for i in 1:N};
  final parameter Real Ls[N] = {if i == 1 then 0 else rho * dx / 2 * (1 / A[i - 1] + 1 / A[i]) for i in 1:N};
  final parameter Real Rs[N] = {if i == 1 then 0 else 8 * pi * mu * dx / 2 * (1 / A[i - 1]^2 + 1 / A[i]^2) for i in 1:N};
  final parameter Real Rrad = 128 * rho * c / (9 * pi^2 * A[N]);
  final parameter Real Lrad = 8 * rho / (3 * pi * sqrt(pi * A[N]));
  Real ug;
  Real dpSep "pressure drop of the separated flow";
  Real p[N](each start = 0, each fixed = true);
  Real u[N](each start = 0, each fixed = true);
  Real uL(start = 0, fixed = true);
  Real uOut;
  output Real pRad;
protected
  Real tp;
  discrete Real tStart(start = 0, fixed = true);
  discrete Real tNext(start = 1 / f0, fixed = true);
equation
  when time >= tNext then
    tStart = time;
    tNext = pre(tNext) + 1 / f0;
  end when;
  tp = time - tStart;
  ug = if tp < openQ / f0 then Ug * 0.5 * (1 - cos(pi * tp * f0 / openQ))
       elseif tp < (openQ + closeQ) / f0 then Ug * cos(pi / 2 * (tp * f0 - openQ) / closeQ)
       else 0;
  u[1] = ug;
  dpSep = if u[K] > 0 then rho / 2 * (u[K] / A[K])^2 else -rho / 2 * (u[K] / A[K])^2;
  for i in 2:K - 1 loop
    Ls[i] * der(u[i]) = p[i - 1] - p[i] - Rs[i] * u[i];
  end for;
  Ls[K] * der(u[K]) = p[K - 1] - p[K] - Rs[K] * u[K] - dpSep;
  for i in K + 1:N loop
    Ls[i] * der(u[i]) = p[i - 1] - p[i] - Rs[i] * u[i];
  end for;
  for i in 1:N - 1 loop
    Cs[i] * der(p[i]) = u[i] - u[i + 1];
  end for;
  Cs[N] * der(p[N]) = u[N] - uOut;
  Lrad * der(uL) = p[N];
  uOut = uL + p[N] / Rrad;
  pRad = rho / (4 * pi) * (p[N] / Lrad + der(p[N]) / Rrad);
end VocalTract;
